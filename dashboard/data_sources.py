"""Load live MBTA vehicles for the dashboard.

SOURCE=mbta      -> MBTA V3 API directly (default; no AWS needed, good for demos)
SOURCE=dynamodb  -> Member 2's latest-state table (the real AWS pipeline)

Both sources return the same flat records, so the dashboard does not care
where the data came from.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

MBTA_URL = "https://api-v3.mbta.com/vehicles"

# Names from infra/m2_processor.yaml (stack theclouders-mbta-m2-dev, Sydney).
DEFAULT_TABLE = "theclouders-mbta-m2-dev-latest"
DEFAULT_REGION = "ap-southeast-2"

# The latest table keeps a row for every vehicle ever seen, so hide vehicles
# that have not reported recently (see docs/member3_handover.md, query 1).
FRESH_MINUTES = int(os.getenv("FRESH_MINUTES", "10"))


def _num(value: Any, minimum: float, maximum: float) -> float | None:
    """DynamoDB returns Decimal; MBTA returns float or null. Anything unusable is None."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    number = float(value)
    return number if minimum <= number <= maximum else None  # False for NaN and infinity


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def to_record(
    payload: dict[str, Any],
    updated_at: str | None,
    collected_at: str | None = None,
    source_updated_at: str | None = None,
) -> dict[str, Any]:
    """Flatten one vehicle payload (record_schema.md) into a dashboard row.

    The processor already nulls bad values, but the table can hold rows written before it
    did, and direct MBTA mode does not pass through it.
    """
    route_id = _text(payload.get("route_id"))
    return {
        "vehicle_id": _text(payload.get("id")),
        "label": _text(payload.get("label")),
        "route_id": route_id,
        "route_name": _text(payload.get("route_name")) or route_id,
        "current_status": _text(payload.get("current_status")),
        "trip_headsign": _text(payload.get("trip_headsign")),
        "stop_name": _text(payload.get("stop_name")),
        "latitude": _num(payload.get("latitude"), -90, 90),
        "longitude": _num(payload.get("longitude"), -180, 180),
        "speed": _num(payload.get("speed"), 0, 1000),
        "direction_id": _num(payload.get("direction_id"), 0, 1),
        "stop_sequence": _num(payload.get("current_stop_sequence"), 0, 1_000_000),
        "occupancy_status": _text(payload.get("occupancy_status")),
        "updated_at": _text(updated_at),
        "collected_at": _text(collected_at),
        "source_updated_at": _text(source_updated_at),
    }


def records_from_dynamodb_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert rows of the M2 `latest` table into dashboard records."""
    return [
        to_record(
            item["payload"] if isinstance(item.get("payload"), dict) else {},
            item.get("effective_updated_at"),
            item.get("collected_at"),
            item.get("source_updated_at"),
        )
        for item in items
    ]


def now_iso() -> str:
    """UTC now in the collector's format, YYYY-MM-DDTHH:MM:SS.mmmZ."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def mbta_headers() -> dict[str, str]:
    key = os.getenv("MBTA_API_KEY")
    return {"x-api-key": key} if key else {}


def mbta_params() -> dict[str, str]:
    """Query for direct MBTA mode. ROUTE_IDS (for example Red,Orange,1) matches the collector's routes."""
    params = {"include": "route,trip,stop"}
    routes = ",".join(r.strip() for r in os.getenv("ROUTE_IDS", "").split(",") if r.strip())
    if routes:
        params["filter[route]"] = routes
    return params


def table_name() -> str:
    return os.getenv("DYNAMODB_TABLE", DEFAULT_TABLE)


def region() -> str:
    return os.getenv("AWS_REGION", DEFAULT_REGION)


def parse_vehicles(
    vehicles: list[dict[str, Any]],
    included: dict[tuple[str, str], dict[str, Any]],
    collected_at: str,
) -> list[dict[str, Any]]:
    """Turn JSON:API vehicle resources (+ included route/trip/stop attributes) into records."""

    def rel_id(vehicle: dict, name: str) -> str | None:
        data = (vehicle.get("relationships", {}).get(name) or {}).get("data")
        return data.get("id") if data else None

    records = []
    for v in vehicles:
        a = v.get("attributes", {})
        route_id, trip_id, stop_id = rel_id(v, "route"), rel_id(v, "trip"), rel_id(v, "stop")
        payload = {
            **a,
            "id": v["id"],
            "route_id": route_id,
            "route_name": included.get(("route", route_id), {}).get("long_name"),
            "trip_headsign": included.get(("trip", trip_id), {}).get("headsign"),
            "stop_name": included.get(("stop", stop_id), {}).get("name"),
        }
        records.append(to_record(payload, a.get("updated_at"), collected_at, a.get("updated_at")))
    return records


def from_mbta() -> list[dict[str, Any]]:
    """Fetch vehicles straight from the MBTA API (same fields as the pipeline)."""
    import requests

    collected_at = now_iso()
    resp = requests.get(MBTA_URL, params=mbta_params(), headers=mbta_headers(), timeout=10)
    resp.raise_for_status()
    body = resp.json()
    included = {(r["type"], r["id"]): r.get("attributes", {}) for r in body.get("included", [])}
    return parse_vehicles(body.get("data", []), included, collected_at)


def from_dynamodb() -> list[dict[str, Any]]:
    """Scan the M2 latest-state table for vehicles updated in the last few minutes."""
    import boto3
    from boto3.dynamodb.conditions import Attr

    table = boto3.resource("dynamodb", region_name=region()).Table(table_name())
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=FRESH_MINUTES)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    kwargs: dict[str, Any] = {"FilterExpression": Attr("effective_updated_at").gte(cutoff)}
    items: list[dict[str, Any]] = []
    while True:
        resp = table.scan(**kwargs)
        items += resp["Items"]
        if "LastEvaluatedKey" not in resp:
            break
        kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
    return records_from_dynamodb_items(items)


def source_name() -> str:
    return "dynamodb" if os.getenv("SOURCE", "mbta").lower() == "dynamodb" else "mbta"


def load_records() -> list[dict[str, Any]]:
    """Return vehicles with a position, from the configured source."""
    records = from_dynamodb() if source_name() == "dynamodb" else from_mbta()
    return [r for r in records if r["latitude"] is not None and r["longitude"] is not None]
