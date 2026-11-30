"""Render the SAM source as plain CloudFormation using a prepackaged Lambda ZIP."""

import argparse
import json
from pathlib import Path

from cfnlint.decode import cfn_yaml

SOURCE = Path(__file__).resolve().parents[1] / "template.yaml"


def render(source):
    template = cfn_yaml.loads(source)
    if (
        template.pop("Transform") != "AWS::Serverless-2016-10-31"
        or "Globals" in template
    ):
        raise ValueError("Unexpected SAM template structure")

    resources = template["Resources"]
    sam_resources = [
        name
        for name, resource in resources.items()
        if resource["Type"].startswith("AWS::Serverless::")
    ]
    if sam_resources != ["Collector"]:
        raise ValueError("Expected only the Collector to use SAM")

    collector = resources["Collector"]
    properties = collector["Properties"]
    if (
        collector["Type"] != "AWS::Serverless::Function"
        or properties.pop("CodeUri") != "producer/"
    ):
        raise ValueError("Unexpected Collector package source")
    collector["Type"] = "AWS::Lambda::Function"
    properties["Code"] = {
        "S3Bucket": {"Ref": "CollectorCodeBucket"},
        "S3Key": {"Ref": "CollectorCodeKey"},
    }
    properties["Tags"] = [
        {"Key": key, "Value": value} for key, value in properties["Tags"].items()
    ]
    parameters = template["Parameters"]
    parameters["CollectorCodeBucket"] = {
        "Type": "String",
        "MinLength": 3,
        "Description": "S3 bucket in this stack's Region containing the collector ZIP.",
    }
    parameters["CollectorCodeKey"] = {
        "Type": "String",
        "MinLength": 1,
        "Description": "S3 object key of the collector ZIP. Use a new key for each build.",
    }
    return template


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output", type=Path, help="path for the generated JSON template"
    )
    args = parser.parse_args()
    template = render(SOURCE.read_text(encoding="utf-8"))
    args.output.write_text(json.dumps(template, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
