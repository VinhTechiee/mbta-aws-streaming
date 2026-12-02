"""Decode, validate, and convert Kinesis vehicle records for DynamoDB."""

from __future__ import annotations

import base64
import json
import math
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any


class ValidationError(ValueError):
    """Raised when a Kinesis record fails contract decoding or validation."""


def decode_kinesis_record(kinesis_record: dict[str, Any]) -> dict[str, Any]:
    """Strictly decode Base64, UTF-8, and JSON from a Lambda Kinesis event item."""
    if not isinstance(kinesis_record, dict):
        raise ValidationError("Kinesis event item must be an object")
    kinesis_meta = kinesis_record.get("kinesis")
    if not isinstance(kinesis_meta, dict):
        raise ValidationError("Missing 'kinesis' metadata object")
    encoded = kinesis_meta.get("data")
    if not isinstance(encoded, str) or not encoded:
        raise ValidationError("Missing or empty 'kinesis.data'")
    try:
        raw_bytes = base64.b64decode(encoded, validate=True)
        text = raw_bytes.decode("utf-8")
        envelope = json.loads(text)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValidationError("Invalid Base64, UTF-8, or JSON payload") from exc
    if not isinstance(envelope, dict):
        raise ValidationError("Decoded Kinesis payload must be a JSON object")
    return envelope


def parse_offset_aware_iso8601(value: Any) -> datetime | None:
    """Parse an offset-aware ISO-8601 timestamp string, returning None if invalid."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if dt.utcoffset() is None:
        return None
    return dt


def format_utc_millis(dt: datetime) -> str:
    """Format a timezone-aware datetime as UTC ISO-8601 with milliseconds and Z."""
    return dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def format_utc_micros(dt: datetime) -> str:
    """Format a timezone-aware datetime as fixed-width UTC ISO-8601 for sorting."""
    return dt.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def to_dynamodb_value(value: Any) -> Any:
    """Recursively convert floats to Decimal without rounding, preserving nulls."""
    if value is None or isinstance(value, (str, bool, int, Decimal)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValidationError("Non-finite float value is not allowed")
        return Decimal(str(value))
    if isinstance(value, list):
        return [to_dynamodb_value(item) for item in value]
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise ValidationError("Object keys must be strings")
        return {key: to_dynamodb_value(item) for key, item in value.items()}
    raise ValidationError(
        f"Unsupported value type for DynamoDB: {type(value).__name__}"
    )


def validate_and_parse_envelope(envelope: dict[str, Any]) -> dict[str, Any]:
    """Validate an MBTA vehicle contract envelope and normalize UTC timestamps."""
    if envelope.get("dataset") != "vehicle":
        raise ValidationError("Expected envelope 'dataset' to equal 'vehicle'")

    collected_raw = envelope.get("collected_at")
    collected_dt = parse_offset_aware_iso8601(collected_raw)
    if collected_dt is None:
        raise ValidationError("Expected offset-aware ISO-8601 'collected_at' timestamp")

    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        raise ValidationError("Expected 'payload' to be an object")

    vehicle_id = payload.get("id")
    if not isinstance(vehicle_id, str) or not vehicle_id.strip():
        raise ValidationError("Expected non-empty string 'payload.id'")

    source_raw = envelope.get("source_updated_at")
    source_dt = parse_offset_aware_iso8601(source_raw)
    effective_dt = source_dt if source_dt is not None else collected_dt

    route_id = payload.get("route_id")
    if route_id is not None and not isinstance(route_id, str):
        raise ValidationError("Expected 'payload.route_id' to be a string or null")
    partition_key = route_id if isinstance(route_id, str) and route_id else vehicle_id

    return {
        "dataset": "vehicle",
        "vehicle_id": vehicle_id,
        "partition_key": partition_key,
        "collected_at": format_utc_millis(collected_dt),
        "collected_at_sort": format_utc_micros(collected_dt),
        "source_updated_at": source_raw if source_dt is not None else None,
        "effective_updated_at": format_utc_micros(effective_dt),
        "payload": to_dynamodb_value(payload),
    }
