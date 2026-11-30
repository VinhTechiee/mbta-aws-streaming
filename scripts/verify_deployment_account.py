"""Verify the pinned TheClouders Sydney account using read-only STS."""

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
ACCOUNT_PATTERN = re.compile(r"[0-9]{12}")
# Fingerprint of the protected ThinkAlpha account, independent of the allowlist.
THINKALPHA_ACCOUNT_HASH = (
    "90abeb3b8bf33b65a7be7ef4657371096d8ec1fd92aa1e3d97e83d751f7c978c"
)
STS_COMMAND = [
    "aws",
    "sts",
    "get-caller-identity",
    "--profile",
    "mbta-aws",
    "--region",
    "ap-southeast-2",
    "--endpoint-url",
    "https://sts.ap-southeast-2.amazonaws.com",
    "--output",
    "json",
    "--no-cli-pager",
    "--no-cli-auto-prompt",
]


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
        return (
            template["Parameters"]["TheCloudersAccountId"],
            template["Rules"]["ConfirmProjectAccount"],
            template["Conditions"]["InTheCloudersProject"],
        )
    except (OSError, AttributeError, KeyError, TypeError, ValueError, YAMLError):
        raise ValueError(f"Missing or invalid account guard in {path.name}.") from None


def verify(expected, check_build):
    guard = read_guarded_template(SOURCE)
    allowed = guard[0].get("AllowedValues")
    if allowed == ["UNCONFIRMED"]:
        raise ValueError("The dedicated TheClouders account has not been confirmed.")
    if not ACCOUNT_PATTERN.fullmatch(expected) or allowed != [expected]:
        raise ValueError(
            "The confirmed account must match the single 12-digit template allowlist entry."
        )
    if hashlib.sha256(expected.encode("ascii")).hexdigest() == THINKALPHA_ACCOUNT_HASH:
        raise ValueError("The ThinkAlpha account is excluded from deployment.")
    if check_build and read_guarded_template(BUILT) != guard:
        raise ValueError(
            "The SAM build has a different account guard. Rebuild from template.yaml."
        )
    try:
        result = subprocess.run(
            STS_COMMAND, capture_output=True, text=True, check=True, timeout=30
        )
        account = json.loads(result.stdout)["Account"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        raise ValueError(
            "Could not verify the mbta-aws caller identity in Sydney."
        ) from None
    if account != expected:
        raise ValueError(
            "The mbta-aws caller account differs from the confirmed TheClouders account."
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--expected-account",
        required=True,
        help="confirmed TheClouders project account ID",
    )
    parser.add_argument(
        "--check-build",
        action="store_true",
        help="also verify the local SAM build's guard",
    )
    args = parser.parse_args()
    try:
        verify(args.expected_account, args.check_build)
    except ValueError as error:
        parser.exit(1, f"Deployment blocked. {error}\n")
    print("Verified the pinned TheClouders account for mbta-aws in ap-southeast-2.")


if __name__ == "__main__":
    main()
