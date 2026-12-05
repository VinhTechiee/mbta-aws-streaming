import base64
import hashlib
import json
import re
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from capture_vehicle import summarize
from producer.handler import normalize
from scripts import verify_deployment_account as guard

FIXTURES = Path(__file__).resolve().parents[1] / "sample_data"
ACCOUNT = "111122223333"


class DeploymentGuardTests(unittest.TestCase):
    def setUp(self):
        approved = patch.object(
            guard,
            "APPROVED_ACCOUNT_HASH",
            hashlib.sha256(ACCOUNT.encode("ascii")).hexdigest(),
        )
        approved.start()
        self.addCleanup(approved.stop)
        self.guarded = (
            {"Type": "String", "AllowedPattern": "[0-9]{12}"},
            guard.PROJECT_CONDITION,
        )

    def write_template(self, resources):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name, "template.yaml")
        template = {
            "Parameters": {"TheCloudersAccountId": self.guarded[0]},
            "Conditions": {"InTheCloudersProject": guard.PROJECT_CONDITION},
            "Resources": {
                name: {"Condition": "InTheCloudersProject", **resource}
                for name, resource in resources.items()
            },
            "Outputs": {"Out": {"Condition": "InTheCloudersProject", "Value": "x"}},
        }
        path.write_text(json.dumps(template), encoding="utf-8")
        return path

    def test_repository_template_keeps_guard_and_namespace(self):
        parameter, condition = guard.read_guarded_template(guard.SOURCE)
        self.assertNotIn("Default", parameter)
        self.assertEqual(parameter["AllowedPattern"], "[0-9]{12}")
        self.assertEqual(condition, guard.PROJECT_CONDITION)
        missing_build = guard.ROOT / ".aws-sam" / "missing" / "template.yaml"
        with self.assertRaisesRegex(ValueError, r"\.aws-sam/missing/template\.yaml"):
            guard.read_guarded_template(missing_build)

    def test_names_outside_the_stack_namespace_are_rejected(self):
        role = {
            "Path": "/theclouders/mbta/",
            "RoleName": {"Fn::Sub": "${AWS::StackName}-r"},
        }
        cases = {
            "Bucket.BucketName is not derived": {
                "Bucket": {
                    "Type": "AWS::S3::Bucket",
                    "Properties": {"BucketName": "shared-name"},
                }
            },
            "Topic.TopicName is not derived": {
                "Topic": {
                    "Type": "AWS::SNS::Topic",
                    "Properties": {"TopicName": {"Fn::Sub": "alerts-${AWS::Region}"}},
                }
            },
            "Role does not use the /theclouders/mbta/ IAM path": {
                "Role": {"Type": "AWS::IAM::Role", "Properties": {**role, "Path": "/"}}
            },
            "Queue.QueueName is not derived": {
                "Queue": {
                    "Type": "AWS::SQS::Queue",
                    "Properties": {"QueueName": {"Ref": "TheCloudersAccountId"}},
                }
            },
            "Mapping.FunctionName is not derived": {
                "Mapping": {
                    "Type": "AWS::Lambda::EventSourceMapping",
                    "Properties": {"FunctionName": {"Fn::GetAtt": "Elsewhere.Arn"}},
                }
            },
        }
        for message, resources in cases.items():
            with self.subTest(message):
                with self.assertRaisesRegex(ValueError, re.escape(message)):
                    guard.read_guarded_template(self.write_template(resources))
        allowed = {
            "Role": {"Type": "AWS::IAM::Role", "Properties": role},
            "Config": {
                "Type": "AWS::Lambda::EventInvokeConfig",
                "Properties": {"FunctionName": {"Ref": "Role"}},
            },
            "Mapping": {
                "Type": "AWS::Lambda::EventSourceMapping",
                "Properties": {"FunctionName": {"Fn::GetAtt": ["Role", "Arn"]}},
            },
        }
        self.assertEqual(
            guard.read_guarded_template(self.write_template(allowed)), self.guarded
        )

    @patch.object(guard.subprocess, "run")
    def test_unapproved_account_or_weakened_template_fails_before_aws(self, run):
        with patch.object(guard, "read_guarded_template", return_value=self.guarded):
            for account in ("222233334444", "12345", "11112222333a"):
                with self.assertRaisesRegex(ValueError, "not the approved"):
                    guard.verify(account, False)
        weakened = (
            ({**self.guarded[0], "Default": ACCOUNT}, guard.PROJECT_CONDITION),
            (
                self.guarded[0],
                {"Fn::Equals": [{"Ref": "AWS::Region"}, "ap-southeast-2"]},
            ),
        )
        for template_guard in weakened:
            with patch.object(
                guard, "read_guarded_template", return_value=template_guard
            ):
                with self.assertRaisesRegex(ValueError, "must keep the account"):
                    guard.verify(ACCOUNT, False)
        with patch.object(
            guard, "read_guarded_template", side_effect=[self.guarded, ({}, {})]
        ):
            with self.assertRaisesRegex(ValueError, "Rebuild"):
                guard.verify(ACCOUNT, True)
        run.assert_not_called()

    @patch.object(guard.subprocess, "run")
    def test_sts_must_return_the_approved_account(self, run):
        with patch.object(guard, "read_guarded_template", return_value=self.guarded):
            run.return_value.stdout = '{"Account":"222233334444"}'
            with self.assertRaisesRegex(ValueError, "differs"):
                guard.verify(ACCOUNT, True)
            run.return_value.stdout = "unparseable"
            with self.assertRaisesRegex(ValueError, "Could not verify"):
                guard.verify(ACCOUNT, True)
            run.side_effect = subprocess.CalledProcessError(1, "aws")
            with self.assertRaisesRegex(ValueError, "Could not verify"):
                guard.verify(ACCOUNT, True)
        for command in (guard.STS_COMMAND, guard.STACK_COMMAND):
            self.assertEqual(command[command.index("--profile") + 1], "mbta-aws")
            self.assertEqual(command[command.index("--region") + 1], "ap-southeast-2")
        self.assertEqual(
            guard.STACK_COMMAND[guard.STACK_COMMAND.index("--stack-name") + 1],
            "theclouders-mbta-dev",
        )

    @patch.object(guard.subprocess, "run")
    def test_existing_collector_stack_must_carry_mbta_tags(self, run):
        identity = subprocess.CompletedProcess(
            [], 0, json.dumps({"Account": ACCOUNT}), ""
        )

        def stack(tags):
            body = {"Stacks": [{"StackName": "theclouders-mbta-dev", "Tags": tags}]}
            return subprocess.CompletedProcess([], 0, json.dumps(body), "")

        owned = [
            {"Key": "Project", "Value": "TheCloudersMBTA"},
            {"Key": "Environment", "Value": "dev"},
        ]
        missing = subprocess.CompletedProcess(
            [],
            254,
            "",
            "An error occurred (ValidationError): Stack with id theclouders-mbta-dev does not exist",
        )
        denied = subprocess.CompletedProcess(
            [], 254, "", "An error occurred (AccessDenied)"
        )
        with patch.object(guard, "read_guarded_template", return_value=self.guarded):
            run.side_effect = [identity, missing]
            self.assertEqual(guard.verify(ACCOUNT, False), "absent")
            run.side_effect = [identity, stack(owned)]
            self.assertEqual(guard.verify(ACCOUNT, False), "owned")
            for foreign in (
                [],
                owned[:1],
                [{"Key": "Project", "Value": "ThinkAlpha"}, owned[1]],
            ):
                run.side_effect = [identity, stack(foreign)]
                with self.assertRaisesRegex(
                    ValueError, "without the MBTA ownership tags"
                ):
                    guard.verify(ACCOUNT, False)
            for unreadable in (denied, subprocess.CompletedProcess([], 0, "{}", "")):
                run.side_effect = [identity, unreadable]
                with self.assertRaisesRegex(ValueError, "Could not read stack"):
                    guard.verify(ACCOUNT, False)
            run.side_effect = [identity, subprocess.TimeoutExpired("aws", 30)]
            with self.assertRaisesRegex(ValueError, "Could not read stack"):
                guard.verify(ACCOUNT, False)


class CaptureContractTests(unittest.TestCase):
    def test_public_schema_is_normalized_and_summarized(self):
        document = json.loads(
            (FIXTURES / "mbta_vehicles_response.synthetic.json").read_bytes()
        )
        attributes = document["data"][0]["attributes"]
        attributes["revenue"] = "REVENUE"
        collected = "2026-11-29T14:00:05.000Z"
        normalized = next(normalize(document, collected))
        self.assertEqual(normalized["payload"]["revenue_status"], "REVENUE")
        attributes["revenue_status"] = None
        self.assertIsNone(
            next(normalize(document, collected))["payload"]["revenue_status"]
        )
        del attributes["revenue_status"]

        report = summarize(
            json.dumps(document).encode(),
            collected,
            "2026-11-29T14:00:06.000Z",
            {"x-ratelimit-limit": "20", "x-ratelimit-remaining": "unrecognized"},
            True,
        )
        self.assertEqual(report["normalized_count"], 1)
        self.assertEqual(report["attributes"]["revenue_status"]["missing"], 1)
        self.assertEqual(report["attributes"]["speed"]["null"], 1)
        self.assertEqual(report["relationships"]["stop"]["null"], 1)
        self.assertEqual(report["relationships"]["route"]["included_match"], 1)
        self.assertEqual(report["timestamps"]["source_offsets"], {"-0500": 1})
        self.assertEqual(report["timestamps"]["age_at_receipt_seconds"], [6, 6, 6])
        self.assertEqual(list(report["rate_headers"].values()), [20, None, None])

    def test_member2_fixtures_match_replay_and_partial_failure_contract(self):
        batch = json.loads((FIXTURES / "member2_batch.synthetic.json").read_bytes())
        expected = json.loads(
            (FIXTURES / "member2_batch_expected.synthetic.json").read_bytes()
        )
        history = set()
        latest = {}
        failures = []
        for item in batch["Records"]:
            record = item["kinesis"]
            try:
                envelope = json.loads(base64.b64decode(record["data"], validate=True))
            except json.JSONDecodeError:
                failures.append({"itemIdentifier": record["sequenceNumber"]})
                continue
            payload = envelope["payload"]
            self.assertEqual(
                record["partitionKey"], payload["route_id"] or payload["id"]
            )
            vehicle = payload["id"]
            collected = envelope["collected_at"]
            index = (
                datetime.fromisoformat(envelope["source_updated_at"] or collected),
                datetime.fromisoformat(collected),
                collected,
            )
            history.add((vehicle, collected))
            latest[vehicle] = max(index, latest.get(vehicle, index))
            if record["sequenceNumber"] == "203":
                self.assertEqual(latest[vehicle][2], "2026-11-29T14:02:00.000Z")

        self.assertEqual(
            [list(key) for key in sorted(history)], expected["history_keys"]
        )
        self.assertEqual(
            {vehicle: value[2] for vehicle, value in latest.items()},
            expected["latest_collected_at"],
        )
        self.assertEqual(
            {"batchItemFailures": failures}, expected["partial_batch_response"]
        )
