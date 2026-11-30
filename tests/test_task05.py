import base64
import hashlib
import json
import subprocess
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
    @patch.object(guard.subprocess, "run")
    def test_pending_account_fails_before_sts(self, sts):
        pending = ({"AllowedValues": ["UNCONFIRMED"]}, {}, {})
        with patch.object(guard, "read_guarded_template", return_value=pending):
            with self.assertRaisesRegex(ValueError, "has not been confirmed"):
                guard.verify(ACCOUNT, False)
        sts.assert_not_called()

    @patch.object(guard.subprocess, "run")
    def test_wrong_pin_protected_account_and_stale_build_fail_before_sts(self, sts):
        pinned = ({"AllowedValues": [ACCOUNT]}, {}, {})
        with patch.object(guard, "read_guarded_template", return_value=pinned):
            with self.assertRaisesRegex(ValueError, "allowlist"):
                guard.verify("222233334444", False)
            with patch.object(
                guard,
                "THINKALPHA_ACCOUNT_HASH",
                hashlib.sha256(ACCOUNT.encode("ascii")).hexdigest(),
            ):
                with self.assertRaisesRegex(ValueError, "excluded"):
                    guard.verify(ACCOUNT, False)

        with patch.object(
            guard, "read_guarded_template", side_effect=[pinned, ({}, {}, {})]
        ):
            with self.assertRaisesRegex(ValueError, "Rebuild"):
                guard.verify(ACCOUNT, True)
        sts.assert_not_called()

    @patch.object(guard.subprocess, "run")
    def test_sts_must_return_the_confirmed_account(self, sts):
        pinned = ({"AllowedValues": [ACCOUNT]}, {}, {})
        with patch.object(guard, "read_guarded_template", return_value=pinned):
            sts.return_value.stdout = '{"Account":"222233334444"}'
            with self.assertRaisesRegex(ValueError, "differs"):
                guard.verify(ACCOUNT, True)
            sts.return_value.stdout = "unparseable"
            with self.assertRaisesRegex(ValueError, "Could not verify"):
                guard.verify(ACCOUNT, True)
            sts.side_effect = subprocess.CalledProcessError(1, "aws")
            with self.assertRaisesRegex(ValueError, "Could not verify"):
                guard.verify(ACCOUNT, True)
            sts.side_effect = None
            sts.return_value.stdout = json.dumps({"Account": ACCOUNT})
            guard.verify(ACCOUNT, True)
            command = sts.call_args.args[0]
            self.assertEqual(command[command.index("--profile") + 1], "mbta-aws")
            self.assertEqual(command[command.index("--region") + 1], "ap-southeast-2")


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
