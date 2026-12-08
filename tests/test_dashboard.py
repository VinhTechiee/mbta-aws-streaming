"""Dashboard data shaping, checked against Member 2's documented `latest` item."""

import os
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dashboard"))

import data_sources  # noqa: E402
from data_sources import records_from_dynamodb_items  # noqa: E402

LATEST_ITEM = {
    "vehicle_id": "demo-vehicle-001",
    "route_id": "Red",
    "effective_updated_at": "2026-11-29T14:01:55.000000Z",
    "collected_at": "2026-11-29T14:04:00.000Z",
    "source_updated_at": "2026-11-29T09:01:55-05:00",
    "payload": {
        "id": "demo-vehicle-001",
        "label": "DEMO",
        "latitude": Decimal("42.36"),
        "longitude": Decimal("-71.06"),
        "speed": None,
        "current_status": "IN_TRANSIT_TO",
        "route_id": "Red",
        "route_name": "Red Line",
        "trip_headsign": "Demo destination",
        "stop_name": None,
    },
}


class DashboardRecordTests(unittest.TestCase):
    def test_latest_item_becomes_flat_json_safe_record(self):
        [record] = records_from_dynamodb_items([LATEST_ITEM])
        self.assertEqual(record["vehicle_id"], "demo-vehicle-001")
        self.assertEqual(record["route_name"], "Red Line")
        self.assertEqual(record["latitude"], 42.36)
        self.assertIsInstance(record["longitude"], float)
        self.assertIsNone(record["speed"])
        self.assertEqual(record["updated_at"], "2026-11-29T14:01:55.000000Z")
        self.assertEqual(record["collected_at"], "2026-11-29T14:04:00.000Z")
        self.assertEqual(record["source_updated_at"], "2026-11-29T09:01:55-05:00")

    def test_vehicle_without_route_falls_back(self):
        item = {
            **LATEST_ITEM,
            "payload": {**LATEST_ITEM["payload"], "route_id": None, "route_name": None},
        }
        [record] = records_from_dynamodb_items([item])
        self.assertIsNone(record["route_id"])
        self.assertIsNone(record["route_name"])

    def test_values_of_the_wrong_type_or_range_become_none(self):
        payload = {
            **LATEST_ITEM["payload"],
            "latitude": "wrong",
            "longitude": Decimal("999"),
            "speed": float("nan"),
            "direction_id": True,
            "current_stop_sequence": -1,
            "current_status": 5,
            "label": "",
        }
        [record] = records_from_dynamodb_items([{**LATEST_ITEM, "payload": payload}])
        for field in (
            "latitude",
            "longitude",
            "speed",
            "direction_id",
            "stop_sequence",
            "current_status",
            "label",
        ):
            self.assertIsNone(record[field], field)
        [record] = records_from_dynamodb_items([{"payload": ["not", "an", "object"]}])
        self.assertIsNone(record["vehicle_id"])


class DashboardConfigTests(unittest.TestCase):
    def test_requirements_can_sign_in_with_an_aws_login_profile(self):
        # Without the crt extra, boto3 raises MissingDependencyException for such profiles.
        root = Path(__file__).resolve().parents[1]
        for name in ("requirements-dev.txt", "dashboard/requirements.txt"):
            self.assertIn("boto3[crt]", (root / name).read_text(encoding="utf-8"), name)

    def test_route_filter_and_table_come_from_the_environment(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(data_sources.mbta_params(), {"include": "route,trip,stop"})
            self.assertEqual(
                data_sources.table_name(), "theclouders-mbta-m2-dev-latest"
            )
            self.assertEqual(data_sources.region(), "ap-southeast-2")
            self.assertEqual(data_sources.source_name(), "mbta")
        with patch.dict(
            os.environ,
            {
                "ROUTE_IDS": " Red, Orange ,1,",
                "DYNAMODB_TABLE": "other-latest",
                "AWS_REGION": "us-east-1",
                "SOURCE": "DynamoDB",
            },
            clear=True,
        ):
            self.assertEqual(
                data_sources.mbta_params(),
                {"include": "route,trip,stop", "filter[route]": "Red,Orange,1"},
            )
            self.assertEqual(data_sources.table_name(), "other-latest")
            self.assertEqual(data_sources.region(), "us-east-1")
            self.assertEqual(data_sources.source_name(), "dynamodb")


if __name__ == "__main__":
    unittest.main()
