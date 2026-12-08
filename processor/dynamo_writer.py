"""Idempotent DynamoDB writers for vehicle history and latest-state tables."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from botocore.exceptions import ClientError


def _is_conditional_check_failed(exc: ClientError) -> bool:
    code = exc.response.get("Error", {}).get("Code", "")
    return code == "ConditionalCheckFailedException"


def build_history_item(
    normalized: dict[str, Any], history_ttl_days: int | None = None
) -> dict[str, Any]:
    """Build an item for the (vehicle_id, collected_at) snapshot history table.

    With history_ttl_days, the item carries expires_at, in epoch seconds, that many
    days after collected_at. DynamoDB TTL deletes it some time after that.
    """
    item = {
        "vehicle_id": normalized["vehicle_id"],
        "collected_at": normalized["collected_at"],
        "partition_key": normalized["partition_key"],
        "dataset": normalized["dataset"],
        "source_updated_at": normalized["source_updated_at"],
        "effective_updated_at": normalized["effective_updated_at"],
        "payload": normalized["payload"],
    }
    if history_ttl_days:
        collected = datetime.fromisoformat(normalized["collected_at"])
        item["expires_at"] = int(
            (collected + timedelta(days=history_ttl_days)).timestamp()
        )
    return item


def build_latest_item(normalized: dict[str, Any]) -> dict[str, Any]:
    """Build an item for the latest-state projection table keyed by vehicle_id."""
    payload = normalized["payload"]
    item: dict[str, Any] = {
        "vehicle_id": normalized["vehicle_id"],
        "collected_at": normalized["collected_at"],
        "collected_at_sort": normalized["collected_at_sort"],
        "effective_updated_at": normalized["effective_updated_at"],
        "source_updated_at": normalized["source_updated_at"],
        "partition_key": normalized["partition_key"],
        "dataset": normalized["dataset"],
        "payload": payload,
    }
    # Omit null route_id at top level so sparse GSI RouteIndex accepts vehicles without a route.
    if payload.get("route_id"):
        item["route_id"] = payload["route_id"]
    return item


def put_history_item(history_table: Any, item: dict[str, Any]) -> bool:
    """Insert a history snapshot once for (vehicle_id, collected_at).

    Returns True if inserted, False if an identical snapshot already existed.
    """
    try:
        history_table.put_item(
            Item=item,
            ConditionExpression=(
                "attribute_not_exists(vehicle_id) AND attribute_not_exists(collected_at)"
            ),
        )
        return True
    except ClientError as exc:
        if _is_conditional_check_failed(exc):
            return False
        raise


def upsert_latest_item(latest_table: Any, item: dict[str, Any]) -> bool:
    """Update latest vehicle state only if the observation is at least as fresh.

    Freshness uses UTC source_updated_at (falling back to collected_at) and
    collected_at_sort as the tiebreaker for equal source instants.
    """
    try:
        latest_table.put_item(
            Item=item,
            ConditionExpression=(
                "attribute_not_exists(vehicle_id) "
                "OR effective_updated_at < :eff "
                "OR (effective_updated_at = :eff AND collected_at_sort <= :coll)"
            ),
            ExpressionAttributeValues={
                ":eff": item["effective_updated_at"],
                ":coll": item["collected_at_sort"],
            },
        )
        return True
    except ClientError as exc:
        if _is_conditional_check_failed(exc):
            return False
        raise


def write_vehicle_observation(
    history_table: Any,
    latest_table: Any,
    normalized: dict[str, Any],
    *,
    history_ttl_days: int | None = None,
) -> dict[str, bool]:
    """Persist both history and latest-state projections for a vehicle record."""
    history_inserted = put_history_item(
        history_table, build_history_item(normalized, history_ttl_days)
    )
    latest_updated = upsert_latest_item(latest_table, build_latest_item(normalized))
    return {
        "history_inserted": history_inserted,
        "latest_updated": latest_updated,
    }
