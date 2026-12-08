import base64
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError
from cfnlint.decode import cfn_yaml

from processor import dynamo_writer, handler, reprocess_raw, validator
from scripts import package_processor
from scripts import verify_deployment_account as guard

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "sample_data"


def _conditional_error() -> ClientError:
    return ClientError(
        {"Error": {"Code": "ConditionalCheckFailedException", "Message": "Failed"}},
        "PutItem",
    )


def _kinesis_item(
    data_bytes: bytes, sequence: str = "900", partition: str = "Red"
) -> dict:
    return {
        "eventSource": "aws:kinesis",
        "eventID": f"shardId-000000000000:{sequence}",
        "kinesis": {
            "partitionKey": partition,
            "sequenceNumber": sequence,
            "data": base64.b64encode(data_bytes).decode("ascii"),
            "approximateArrivalTimestamp": 1795960805,
        },
    }


class FakeHistoryTable:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict] = {}

    def put_item(self, *, Item: dict, ConditionExpression: str) -> dict:
        key = (Item["vehicle_id"], Item["collected_at"])
        if key in self.items:
            raise _conditional_error()
        self.items[key] = deepcopy(Item)
        return {}


class FakeLatestTable:
    def __init__(self) -> None:
        self.items: dict[str, dict] = {}
        self.fail_next = False

    def put_item(
        self,
        *,
        Item: dict,
        ConditionExpression: str,
        ExpressionAttributeValues: dict,
    ) -> dict:
        if self.fail_next:
            self.fail_next = False
            raise ClientError(
                {
                    "Error": {
                        "Code": "ProvisionedThroughputExceededException",
                        "Message": "Throttled",
                    }
                },
                "PutItem",
            )
        vid = Item["vehicle_id"]
        existing = self.items.get(vid)
        new_eff = ExpressionAttributeValues[":eff"]
        new_coll = ExpressionAttributeValues[":coll"]
        if existing is not None:
            old_eff = existing["effective_updated_at"]
            old_coll = existing["collected_at_sort"]
            is_fresher = old_eff < new_eff or (
                old_eff == new_eff and old_coll <= new_coll
            )
            if not is_fresher:
                raise _conditional_error()
        self.items[vid] = deepcopy(Item)
        return {}


class Member2HandoverTests(unittest.TestCase):
    def test_member2_batch_fixture_matches_expected_contract(self) -> None:
        batch = json.loads((FIXTURES / "member2_batch.synthetic.json").read_bytes())
        expected = json.loads(
            (FIXTURES / "member2_batch_expected.synthetic.json").read_bytes()
        )
        history_table = FakeHistoryTable()
        latest_table = FakeLatestTable()

        response = handler.process_batch(
            batch["Records"],
            history_table,
            latest_table,
            run_id="test-batch",
        )

        self.assertEqual(response, expected["partial_batch_response"])
        self.assertEqual(
            [list(key) for key in sorted(history_table.items)],
            expected["history_keys"],
        )
        self.assertEqual(
            {vid: item["collected_at"] for vid, item in latest_table.items.items()},
            expected["latest_collected_at"],
        )

        vehicle_001 = latest_table.items["demo-vehicle-001"]
        self.assertEqual(vehicle_001["payload"]["latitude"], Decimal("42.36"))
        self.assertEqual(vehicle_001["payload"]["longitude"], Decimal("-71.06"))
        self.assertEqual(vehicle_001["route_id"], "Red")

        vehicle_002 = latest_table.items["demo-vehicle-002"]
        self.assertEqual(vehicle_002["partition_key"], "demo-vehicle-002")
        self.assertNotIn("route_id", vehicle_002)
        self.assertEqual(vehicle_002["payload"]["carriages"], [])
        self.assertIsNone(vehicle_002["source_updated_at"])

    def test_single_kinesis_fixture_and_idempotent_replay(self) -> None:
        event = json.loads((FIXTURES / "kinesis_event.synthetic.json").read_bytes())
        history_table = FakeHistoryTable()
        latest_table = FakeLatestTable()

        first = handler.process_batch(event["Records"], history_table, latest_table)
        second = handler.process_batch(event["Records"], history_table, latest_table)

        self.assertEqual(first, {"batchItemFailures": []})
        self.assertEqual(second, {"batchItemFailures": []})
        self.assertEqual(len(history_table.items), 1)
        self.assertEqual(len(latest_table.items), 1)

    def test_empty_batch_returns_no_failures(self) -> None:
        self.assertEqual(
            handler.lambda_handler({"Records": []}, None),
            {"batchItemFailures": []},
        )


class ValidationAndRetryTests(unittest.TestCase):
    def test_rejects_malformed_envelopes_and_non_finite_floats(self) -> None:
        history_table = FakeHistoryTable()
        latest_table = FakeLatestTable()

        bad_base64 = {"kinesis": {"sequenceNumber": "1", "data": "!!!not-base64!!!"}}
        wrong_dataset = _kinesis_item(
            json.dumps(
                {
                    "dataset": "alert",
                    "collected_at": "2026-11-29T14:00:05.000Z",
                    "payload": {"id": "a-1"},
                }
            ).encode(),
            sequence="2",
        )
        naive_timestamp = _kinesis_item(
            json.dumps(
                {
                    "dataset": "vehicle",
                    "collected_at": "2026-11-29T14:00:05",
                    "payload": {"id": "v-1"},
                }
            ).encode(),
            sequence="3",
        )
        missing_id = _kinesis_item(
            json.dumps(
                {
                    "dataset": "vehicle",
                    "collected_at": "2026-11-29T14:00:05.000Z",
                    "payload": {"id": "  "},
                }
            ).encode(),
            sequence="4",
        )

        result = handler.process_batch(
            [bad_base64, wrong_dataset, naive_timestamp, missing_id],
            history_table,
            latest_table,
        )
        self.assertEqual(
            result,
            {
                "batchItemFailures": [
                    {"itemIdentifier": "1"},
                    {"itemIdentifier": "2"},
                    {"itemIdentifier": "3"},
                    {"itemIdentifier": "4"},
                ]
            },
        )
        with self.assertRaises(validator.ValidationError):
            validator.to_dynamodb_value(float("nan"))

    def test_invalid_source_updated_at_falls_back_to_collected_at(self) -> None:
        normalized = validator.validate_and_parse_envelope(
            {
                "dataset": "vehicle",
                "collected_at": "2026-11-29T14:00:05.000Z",
                "source_updated_at": "invalid-stamp",
                "payload": {"id": "v-99", "latitude": 42.35},
            }
        )
        self.assertIsNone(normalized["source_updated_at"])
        self.assertEqual(
            normalized["effective_updated_at"],
            "2026-11-29T14:00:05.000000Z",
        )

    def test_partial_write_failure_retries_idempotently(self) -> None:
        record = json.loads((FIXTURES / "vehicle_record.synthetic.json").read_bytes())
        event_item = _kinesis_item(json.dumps(record).encode(), sequence="301")
        history_table = FakeHistoryTable()
        latest_table = FakeLatestTable()
        latest_table.fail_next = True

        first = handler.process_batch([event_item], history_table, latest_table)
        self.assertEqual(first, {"batchItemFailures": [{"itemIdentifier": "301"}]})
        self.assertEqual(len(history_table.items), 1)
        self.assertEqual(len(latest_table.items), 0)

        retry = handler.process_batch([event_item], history_table, latest_table)
        self.assertEqual(retry, {"batchItemFailures": []})
        self.assertEqual(len(history_table.items), 1)
        self.assertEqual(len(latest_table.items), 1)


def _envelope(payload: dict, **fields: str) -> dict:
    return {
        "dataset": "vehicle",
        "collected_at": "2026-11-29T14:00:05.000Z",
        "payload": {"id": "v-1", **payload},
        **fields,
    }


class DataQualityTests(unittest.TestCase):
    def test_unusable_values_are_nulled_and_the_record_is_kept(self) -> None:
        bad = {
            "latitude": "wrong",
            "longitude": 999,
            "speed": -1,
            "bearing": True,
            "direction_id": 0.5,
            "current_stop_sequence": "7",
            "current_status": 5,
            "label": ["x"],
        }
        item = _kinesis_item(
            json.dumps(_envelope({**bad, "stop_id": "s1", "extra": 1})).encode()
        )
        latest = FakeLatestTable()
        with self.assertLogs(handler.log, level="INFO") as logs:
            result = handler.process_batch([item], FakeHistoryTable(), latest)
        self.assertEqual(result, {"batchItemFailures": []})
        payload = latest.items["v-1"]["payload"]
        self.assertEqual({name: payload[name] for name in bad}, dict.fromkeys(bad))
        self.assertEqual((payload["stop_id"], payload["extra"]), ("s1", 1))
        events = [json.loads(record.getMessage()) for record in logs.records]
        [nulled] = [e for e in events if e["event"] == "record_fields_nulled"]
        self.assertEqual(sorted(nulled["fields"]), sorted(bad))
        self.assertEqual(events[-1]["records_with_nulled_fields"], 1)

    def test_usable_values_are_unchanged(self) -> None:
        good = {
            "latitude": 42,
            "longitude": -71.06,
            "speed": 0.0,
            "bearing": 360,
            "direction_id": 1,
            "current_stop_sequence": 710,
            "current_status": "STOPPED_AT",
            "label": None,
        }
        normalized = validator.validate_and_parse_envelope(_envelope(good))
        self.assertEqual(normalized["nulled_fields"], [])
        self.assertEqual(
            normalized["payload"],
            validator.to_dynamodb_value({"id": "v-1", **good}),
        )

    def test_source_time_far_ahead_does_not_hold_the_latest_row(self) -> None:
        def effective(source: str) -> str:
            envelope = _envelope({}, source_updated_at=source)
            normalized = validator.validate_and_parse_envelope(envelope)
            self.assertEqual(normalized["source_updated_at"], source)
            return normalized["effective_updated_at"]

        self.assertEqual(
            effective("2026-11-29T14:03:00Z"), "2026-11-29T14:03:00.000000Z"
        )
        self.assertEqual(
            effective("2027-11-29T14:00:00Z"), "2026-11-29T14:00:05.000000Z"
        )


class ReplayIdentityTests(unittest.TestCase):
    def replay(self, history: FakeHistoryTable, **options: bool) -> dict:
        raw_bytes = (FIXTURES / "mbta_vehicles_response.synthetic.json").read_bytes()
        mock_s3 = MagicMock()
        mock_s3.get_paginator.return_value.paginate.return_value = [
            {
                "Contents": [
                    {
                        "Key": "raw/vehicle/a.json",
                        "LastModified": datetime(2026, 11, 29, 14, 0, 6, tzinfo=UTC),
                    }
                ]
            }
        ]
        mock_s3.get_object.return_value = {
            "Body": MagicMock(read=MagicMock(return_value=raw_bytes))
        }
        with self.assertLogs(reprocess_raw.log, level="INFO"):
            reprocess_raw.log.info("probe")
            return reprocess_raw.reprocess_raw_prefix(
                bucket="theclouders-raw",
                prefix="raw/vehicle/",
                history_table=history,
                latest_table=FakeLatestTable(),
                s3_client=mock_s3,
                **options,
            )

    def test_object_without_capture_time_is_not_given_a_new_identity(self) -> None:
        history = FakeHistoryTable()
        stats = self.replay(history)
        self.assertEqual(stats["files_without_capture_time"], 1)
        self.assertEqual(history.items, {})

    def test_upload_time_is_used_only_when_asked_for(self) -> None:
        history = FakeHistoryTable()
        stats = self.replay(history, approximate_time=True)
        self.assertEqual(stats["records_written"], 1)
        [(_, collected_at)] = history.items
        self.assertEqual(collected_at, "2026-11-29T14:00:06.000Z")

    def test_dry_run_does_not_report_writes(self) -> None:
        history = FakeHistoryTable()
        stats = self.replay(history, approximate_time=True, dry_run=True)
        self.assertEqual(
            (stats["records_would_write"], stats["records_written"]), (1, 0)
        )
        self.assertEqual(history.items, {})

    def test_command_exits_non_zero_when_the_replay_is_incomplete(self) -> None:
        argv = ["reprocess_raw", "--bucket", "b", "--history-table", "h"]
        argv += ["--latest-table", "l"]
        clean = dict.fromkeys(reprocess_raw.PROBLEM_COUNTS, 0)
        for stats, code in (
            (clean, None),
            ({**clean, "files_without_capture_time": 1}, 1),
            ({**clean, "records_failed": 1}, 1),
        ):
            with (
                self.subTest(stats=stats),
                patch.object(sys, "argv", argv),
                patch("boto3.client"),
                patch("boto3.resource"),
                patch.object(reprocess_raw, "reprocess_raw_prefix", return_value=stats),
                redirect_stdout(io.StringIO()),
            ):
                if code is None:
                    reprocess_raw.main()
                    continue
                with self.assertRaises(SystemExit) as raised:
                    reprocess_raw.main()
                self.assertEqual(raised.exception.code, code)


class ReprocessAndInfraTests(unittest.TestCase):
    def test_reprocess_raw_prefix_replays_idempotently(self) -> None:
        raw_bytes = (FIXTURES / "mbta_vehicles_response.synthetic.json").read_bytes()
        mock_s3 = MagicMock()
        paginator = MagicMock()
        paginator.paginate.return_value = [
            {
                "Contents": [
                    {
                        "Key": "raw/vehicle/2026/11/29/14/vehicle_140005_abc_000.json",
                        "LastModified": datetime(2026, 11, 29, 14, 0, 6, tzinfo=UTC),
                    }
                ]
            }
        ]
        mock_s3.get_paginator.return_value = paginator
        mock_s3.get_object.side_effect = [
            {
                "Body": MagicMock(read=MagicMock(return_value=raw_bytes)),
                "Metadata": {"collected-at": "2026-11-29T14:00:05.000Z"},
            },
            {
                "Body": MagicMock(read=MagicMock(return_value=raw_bytes)),
                "Metadata": {"collected-at": "2026-11-29T14:00:05.000Z"},
            },
        ]

        history_table = FakeHistoryTable()
        latest_table = FakeLatestTable()

        first = reprocess_raw.reprocess_raw_prefix(
            bucket="theclouders-raw",
            prefix="raw/vehicle/2026/11/29/14/",
            history_table=history_table,
            latest_table=latest_table,
            s3_client=mock_s3,
        )
        second = reprocess_raw.reprocess_raw_prefix(
            bucket="theclouders-raw",
            prefix="raw/vehicle/2026/11/29/14/",
            history_table=history_table,
            latest_table=latest_table,
            s3_client=mock_s3,
        )

        self.assertEqual(first["records_written"], 1)
        self.assertEqual(first["history_duplicates"], 0)
        self.assertEqual(second["records_written"], 0)
        self.assertEqual(second["history_duplicates"], 1)

    def test_m2_template_defines_scoped_tables_role_and_esm(self) -> None:
        template = cfn_yaml.loads(
            (ROOT / "infra" / "m2_processor.yaml").read_text(encoding="utf-8")
        )
        resources = template["Resources"]
        self.assertIn("HistoryTable", resources)
        self.assertIn("LatestTable", resources)
        self.assertIn("ProcessorDlq", resources)
        self.assertIn("ConsumerRole", resources)
        self.assertIn("ProcessorFunction", resources)
        self.assertIn("KinesisEventSourceMapping", resources)

        esm_props = resources["KinesisEventSourceMapping"]["Properties"]
        self.assertEqual(
            esm_props["FunctionResponseTypes"], ["ReportBatchItemFailures"]
        )
        self.assertTrue(esm_props["BisectBatchOnFunctionError"])
        self.assertEqual(
            resources["ConsumerRole"]["Properties"]["Path"], "/theclouders/mbta/"
        )
        [policy] = resources["ConsumerRole"]["Properties"]["Policies"]
        table_actions = [
            action
            for statement in policy["PolicyDocument"]["Statement"]
            for action in statement["Action"]
            if action.startswith("dynamodb:")
        ]
        # The writer only calls put_item; a new call must be granted here too.
        self.assertEqual(table_actions, ["dynamodb:PutItem"])


class HardeningTests(unittest.TestCase):
    def test_batch_metrics_and_malformed_items_do_not_stop_the_batch(self) -> None:
        record = json.loads((FIXTURES / "vehicle_record.synthetic.json").read_bytes())
        good = _kinesis_item(json.dumps(record).encode(), sequence="10")
        no_meta = {"kinesis": "not-an-object"}
        bad_json = _kinesis_item(b"{not json", sequence="11")
        output = io.StringIO()
        with (
            redirect_stdout(output),
            patch.dict(handler.os.environ, {"AWS_LAMBDA_FUNCTION_NAME": "consumer"}),
            self.assertLogs(handler.log, level="INFO"),
        ):
            result = handler.process_batch(
                [no_meta, good, bad_json, good],
                FakeHistoryTable(),
                FakeLatestTable(),
            )
        self.assertEqual(result, {"batchItemFailures": [{"itemIdentifier": "11"}]})
        [metrics] = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertNotIn("HistoryDuplicates", metrics)
        definition = metrics["_aws"]["CloudWatchMetrics"][0]
        self.assertEqual(definition["Namespace"], "TheCloudersMBTA/Processor")
        self.assertEqual(definition["Dimensions"], [["FunctionName"]])
        self.assertEqual(metrics["FunctionName"], "consumer")
        self.assertEqual(
            {
                name: metrics[name]
                for name in (
                    "RecordsReceived",
                    "HistoryInserted",
                    "LatestUpdated",
                    "RecordsInvalid",
                    "RecordsFailed",
                )
            },
            {
                "RecordsReceived": 4,
                "HistoryInserted": 1,
                "LatestUpdated": 2,
                "RecordsInvalid": 2,
                "RecordsFailed": 1,
            },
        )

    def test_history_items_expire_relative_to_collected_at(self) -> None:
        normalized = validator.validate_and_parse_envelope(
            {
                "dataset": "vehicle",
                "collected_at": "2026-11-29T14:00:05.000Z",
                "payload": {"id": "v-1"},
            }
        )
        item = dynamo_writer.build_history_item(normalized, 7)
        expected = datetime(2026, 11, 29, 14, 0, 5, tzinfo=UTC) + timedelta(days=7)
        self.assertEqual(item["expires_at"], int(expected.timestamp()))
        self.assertNotIn("expires_at", dynamo_writer.build_history_item(normalized))
        self.assertNotIn("expires_at", dynamo_writer.build_latest_item(normalized))
        for value, days in (("", 7), ("3", 3), ("0", None), ("abc", 7)):
            with self.subTest(value=value):
                with (
                    patch.dict(handler.os.environ, {"HISTORY_TTL_DAYS": value}),
                    self.assertLogs(handler.log, level="INFO"),
                ):
                    handler.log.info("probe")
                    self.assertEqual(handler.history_ttl_days(), days)

    def test_reprocess_skips_an_unreadable_object_and_continues(self) -> None:
        raw_bytes = (FIXTURES / "mbta_vehicles_response.synthetic.json").read_bytes()
        mock_s3 = MagicMock()
        mock_s3.get_paginator.return_value.paginate.return_value = [
            {
                "Contents": [
                    {"Key": "raw/vehicle/a.json"},
                    {"Key": "raw/vehicle/b.json"},
                    {"Key": "raw/vehicle/c.json"},
                ]
            }
        ]
        mock_s3.get_object.side_effect = [
            RuntimeError("access denied"),
            {"Body": MagicMock(read=MagicMock(return_value=b"{truncated"))},
            {
                "Body": MagicMock(read=MagicMock(return_value=raw_bytes)),
                "Metadata": {"collected-at": "2026-11-29T14:00:05.000Z"},
            },
        ]
        history_table = FakeHistoryTable()
        with self.assertLogs(reprocess_raw.log, level="ERROR"):
            stats = reprocess_raw.reprocess_raw_prefix(
                bucket="theclouders-raw",
                prefix="raw/vehicle/",
                history_table=history_table,
                latest_table=FakeLatestTable(),
                s3_client=mock_s3,
                history_ttl_days=7,
            )
        self.assertEqual(stats["files_scanned"], 3)
        self.assertEqual(stats["files_failed"], 2)
        self.assertEqual(stats["records_written"], 1)
        [item] = history_table.items.values()
        self.assertIn("expires_at", item)

    def test_m2_template_hardening_and_namespace(self) -> None:
        template = cfn_yaml.loads(
            (ROOT / "infra" / "m2_processor.yaml").read_text(encoding="utf-8")
        )
        resources = template["Resources"]
        self.assertEqual(list(guard.namespace_violations(resources)), [])
        history = resources["HistoryTable"]
        self.assertEqual(
            history["Properties"]["TimeToLiveSpecification"],
            {"AttributeName": "expires_at", "Enabled": True},
        )
        for name in ("HistoryTable", "LatestTable"):
            self.assertEqual(resources[name]["DeletionPolicy"], "RetainExceptOnCreate")
            self.assertEqual(resources[name]["UpdateReplacePolicy"], "Retain")
        variables = resources["ProcessorFunction"]["Properties"]["Environment"][
            "Variables"
        ]
        self.assertEqual(variables["HISTORY_TTL_DAYS"], {"Ref": "HistoryRetentionDays"})
        for name, resource in resources.items():
            tags = resource["Properties"].get("Tags")
            if tags is not None:
                self.assertEqual(
                    {tag["Key"]: tag["Value"] for tag in tags},
                    {"Project": "TheCloudersMBTA", "Environment": "dev"},
                    name,
                )


class PackagingTests(unittest.TestCase):
    def test_processor_zip_is_reproducible_and_self_contained(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            first = package_processor.build(Path(directory, "a.zip"))
            second = package_processor.build(Path(directory, "b.zip"))
            self.assertEqual(first["sha256"], second["sha256"])
            self.assertEqual(
                first["key"],
                f"mbta/processor/dev/processor-{first['sha256'][:16]}.zip",
            )
            # The Lambda handler must import from the zip alone, without producer/.
            probe = (
                "import sys; sys.path[:0] = [sys.argv[1]]; "
                "import processor.handler as h; "
                "assert h.lambda_handler({'Records': []}, None) == "
                "{'batchItemFailures': []}"
            )
            subprocess.run(
                [sys.executable, "-I", "-c", probe, first["zip"]],
                check=True,
                capture_output=True,
                cwd=directory,
            )

    def test_bootstrap_bucket_stays_in_the_namespace(self) -> None:
        template = cfn_yaml.loads(
            (ROOT / "infra" / "bootstrap.yaml").read_text(encoding="utf-8")
        )
        resources = template["Resources"]
        self.assertEqual(list(guard.namespace_violations(resources)), [])
        bucket = resources["ArtifactBucket"]
        self.assertEqual(bucket["DeletionPolicy"], "RetainExceptOnCreate")
        self.assertTrue(
            all(bucket["Properties"]["PublicAccessBlockConfiguration"].values())
        )
        statement = resources["ArtifactBucketPolicy"]["Properties"]["PolicyDocument"][
            "Statement"
        ][0]
        self.assertEqual(
            (statement["Effect"], statement["Condition"]),
            ("Deny", {"Bool": {"aws:SecureTransport": "false"}}),
        )


if __name__ == "__main__":
    unittest.main()
