"""Verify the approved MBTA account and stack namespace using read-only AWS calls.

The MBTA project shares the owner's personal AWS account with ThinkAlpha. The
account itself is approved, so isolation comes from the namespace instead: the
fixed collector stack name, physical names derived from that stack name, the
/theclouders/mbta/ IAM path, and the Project and Environment ownership tags.

The guard refuses another account, a template that names a resource outside the
namespace or weakens the account, Region, and stack-name condition, a stale SAM
build, and an existing stack with the collector's name that lacks the MBTA tags.
"""

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

from cfnlint.decode import cfn_yaml
from yaml import YAMLError

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "template.yaml"
BUILT = ROOT / ".aws-sam" / "build" / "template.yaml"
PROFILE = "mbta-aws"
REGION = "ap-southeast-2"
STACK_NAME = "theclouders-mbta-dev"
IAM_PATH = "/theclouders/mbta/"
OWNER_TAGS = {"Project": "TheCloudersMBTA", "Environment": "dev"}
ACCOUNT_PATTERN = re.compile(r"[0-9]{12}")
# SHA-256 of the approved MBTA account ID. The repository is public, so the ID
# itself stays out of Git and is supplied at deployment time. This account is
# shared with ThinkAlpha; changing this value requires a reviewed commit.
APPROVED_ACCOUNT_HASH = (
    "90abeb3b8bf33b65a7be7ef4657371096d8ec1fd92aa1e3d97e83d751f7c978c"
)
# Every resource and output must stay behind this exact condition.
PROJECT_CONDITION = {
    "Fn::And": [
        {"Fn::Equals": [{"Ref": "AWS::AccountId"}, {"Ref": "TheCloudersAccountId"}]},
        {"Fn::Equals": [{"Ref": "AWS::Region"}, REGION]},
        {"Fn::Equals": [{"Ref": "AWS::StackName"}, STACK_NAME]},
    ]
}
# Properties that set a resource's physical name.
NAME_PROPERTIES = (
    "AlarmName",
    "BucketName",
    "DashboardName",
    "FunctionName",
    "LogGroupName",
    "Name",
    "QueueName",
    "RoleName",
    "TableName",
    "TopicName",
)
AWS_OPTIONS = [
    "--profile",
    PROFILE,
    "--region",
    REGION,
    "--output",
    "json",
    "--no-cli-pager",
    "--no-cli-auto-prompt",
]
STS_COMMAND = [
    "aws",
    "sts",
    "get-caller-identity",
    "--endpoint-url",
    f"https://sts.{REGION}.amazonaws.com",
    *AWS_OPTIONS,
]
STACK_COMMAND = [
    "aws",
    "cloudformation",
    "describe-stacks",
    "--stack-name",
    STACK_NAME,
    *AWS_OPTIONS,
]


def stack_scoped(value, resources):
    if not isinstance(value, dict) or len(value) != 1:
        return False
    [(function, argument)] = value.items()
    if function == "Fn::Sub":
        return isinstance(argument, str) and "${AWS::StackName}" in argument
    # A Ref or GetAtt to another resource in this template points at that
    # resource, whose own name is checked. A Ref to a parameter could hold any name.
    if function == "Fn::GetAtt":
        if isinstance(argument, str):
            argument = argument.split(".")
        return (
            isinstance(argument, list) and bool(argument) and argument[0] in resources
        )
    return function == "Ref" and isinstance(argument, str) and argument in resources


def namespace_violations(resources):
    for logical_id, resource in resources.items():
        properties = resource.get("Properties") or {}
        for name in NAME_PROPERTIES:
            if name in properties and not stack_scoped(properties[name], resources):
                yield f"{logical_id}.{name} is not derived from the stack name"
        if (
            resource.get("Type") == "AWS::IAM::Role"
            and properties.get("Path") != IAM_PATH
        ):
            yield f"{logical_id} does not use the {IAM_PATH} IAM path"


def read_guarded_template(path):
    try:
        template = cfn_yaml.loads(path.read_text(encoding="utf-8"))
        scopes = (template["Resources"], template["Outputs"])
        if not all(
            scope
            and all(
                item.get("Condition") == "InTheCloudersProject"
                for item in scope.values()
            )
            for scope in scopes
        ):
            raise ValueError
        guard = (
            template["Parameters"]["TheCloudersAccountId"],
            template["Conditions"]["InTheCloudersProject"],
        )
        violations = list(namespace_violations(template["Resources"]))
    except (OSError, AttributeError, KeyError, TypeError, ValueError, YAMLError):
        raise ValueError(
            f"Missing or invalid account guard in {display(path)}."
        ) from None
    if violations:
        raise ValueError(
            f"{display(path)} leaves the MBTA namespace: {'; '.join(violations)}."
        )
    return guard


def display(path):
    return path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.name


def caller_account():
    try:
        result = subprocess.run(
            STS_COMMAND, capture_output=True, text=True, check=True, timeout=30
        )
        return json.loads(result.stdout)["Account"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        raise ValueError(
            f"Could not verify the {PROFILE} caller identity in {REGION}."
        ) from None


def collector_stack_state():
    """Return 'absent' or 'owned'; refuse a same-named stack that is not MBTA's."""
    unreadable = f"Could not read stack {STACK_NAME} with {PROFILE} in {REGION}."
    try:
        result = subprocess.run(
            STACK_COMMAND, capture_output=True, text=True, check=False, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError(unreadable) from None
    if result.returncode != 0:
        if "does not exist" in (result.stderr or ""):
            return "absent"
        raise ValueError(unreadable)
    try:
        [stack] = json.loads(result.stdout)["Stacks"]
        tags = {tag["Key"]: tag["Value"] for tag in stack.get("Tags") or []}
    except (ValueError, KeyError, TypeError):
        raise ValueError(unreadable) from None
    if any(tags.get(key) != value for key, value in OWNER_TAGS.items()):
        raise ValueError(
            f"Stack {STACK_NAME} exists without the MBTA ownership tags and may "
            "belong to another workload. Do not deploy over it."
        )
    return "owned"


def verify(expected, check_build):
    parameter, condition = read_guarded_template(SOURCE)
    if "Default" in parameter or condition != PROJECT_CONDITION:
        raise ValueError(
            "template.yaml must keep the account, Region, and stack-name condition "
            "and require an explicit TheCloudersAccountId."
        )
    if (
        not ACCOUNT_PATTERN.fullmatch(expected)
        or hashlib.sha256(expected.encode("ascii")).hexdigest() != APPROVED_ACCOUNT_HASH
    ):
        raise ValueError("The account is not the approved MBTA deployment account.")
    if check_build and read_guarded_template(BUILT) != (parameter, condition):
        raise ValueError(
            "The SAM build has a different account guard. Rebuild from template.yaml."
        )
    if caller_account() != expected:
        raise ValueError(
            f"The {PROFILE} caller account differs from the approved MBTA account."
        )
    return collector_stack_state()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--expected-account",
        required=True,
        help="approved MBTA account ID (shared with ThinkAlpha)",
    )
    parser.add_argument(
        "--check-build",
        action="store_true",
        help="also verify the local SAM build's guard",
    )
    args = parser.parse_args()
    try:
        state = verify(args.expected_account, args.check_build)
    except ValueError as error:
        parser.exit(1, f"Deployment blocked. {error}\n")
    detail = "not created yet" if state == "absent" else "owned by MBTA"
    print(
        f"Verified the approved MBTA account for {PROFILE} in {REGION}. "
        f"Stack {STACK_NAME}: {detail}."
    )


if __name__ == "__main__":
    main()
