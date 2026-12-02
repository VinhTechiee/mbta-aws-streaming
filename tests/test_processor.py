import base64
import json
import unittest
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

from botocore.exceptions import ClientError
from cfnlint.decode import cfn_yaml

from processor import handler, reprocess_raw, validator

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


if __name__ == "__main__":
    unittest.main()
