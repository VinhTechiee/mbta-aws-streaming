"""AWS Lambda handler for consuming MBTA vehicle records from Kinesis."""

from __future__ import annotations

import json
import logging
import os
import time
from functools import lru_cache
from typing import Any

from processor.dynamo_writer import write_vehicle_observation
from processor.validator import (
    ValidationError,
    decode_kinesis_record,
    validate_and_parse_envelope,
)

log = logging.getLogger(__name__)
log.setLevel(logging.INFO)

METRIC_NAMESPACE = "TheCloudersMBTA/Processor"
DEFAULT_HISTORY_TTL_DAYS = 7


def emit(event: str, **fields: Any) -> None:
    """Emit a structured JSON log line."""
    log.info(json.dumps({"event": event, **fields}))


def emit_metrics(**counts: int) -> None:
    """Print one CloudWatch Embedded Metric Format line; Lambda turns it into metrics."""
    print(
        json.dumps(
            {
                "_aws": {
                    "Timestamp": int(time.time() * 1000),
                    "CloudWatchMetrics": [
                        {
                            "Namespace": METRIC_NAMESPACE,
                            "Dimensions": [["FunctionName"]],
                            "Metrics": [
                                {"Name": name, "Unit": "Count"} for name in counts
                            ],
                        }
                    ],
                },
                "FunctionName": os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "local"),
                **counts,
            }
        ),
        flush=True,
    )


def sequence_number(item: Any) -> str | None:
    """Return the Kinesis sequence number of an event item, or None if it is absent."""
    meta = item.get("kinesis") if isinstance(item, dict) else None
    sequence = meta.get("sequenceNumber") if isinstance(meta, dict) else None
    return str(sequence) if sequence is not None else None


def history_ttl_days() -> int | None:
    """Days to keep history items; 0 disables expiry. Invalid values use the default."""
    raw = os.environ.get("HISTORY_TTL_DAYS", "")
    try:
        days = int(raw) if raw.strip() else DEFAULT_HISTORY_TTL_DAYS
    except ValueError:
        emit("history_ttl_invalid", value=raw[:20])
        days = DEFAULT_HISTORY_TTL_DAYS
    return days if days > 0 else None


@lru_cache(maxsize=1)
def _dynamodb_resource() -> Any:
    import boto3
    from botocore.config import Config

    config = Config(
        connect_timeout=2,
        read_timeout=3,
        retries={"mode": "standard", "total_max_attempts": 3},
    )
    return boto3.resource("dynamodb", config=config)


def process_batch(
    records: list[dict[str, Any]],
    history_table: Any,
    latest_table: Any,
    *,
    run_id: str | None = None,
    ttl_days: int | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Process Kinesis records and return ReportBatchItemFailures payload."""
    failures: list[dict[str, str]] = []
    inserted_count = 0
    duplicate_count = 0
    latest_updated_count = 0
    invalid_count = 0
    nulled_count = 0

    for item in records:
        sequence = sequence_number(item)
        try:
            envelope = decode_kinesis_record(item)
            normalized = validate_and_parse_envelope(envelope)
            if normalized["nulled_fields"]:
                nulled_count += 1
                emit(
                    "record_fields_nulled",
                    run_id=run_id,
                    sequence=sequence,
                    fields=normalized["nulled_fields"],
                )
            outcome = write_vehicle_observation(
                history_table,
                latest_table,
                normalized,
                history_ttl_days=ttl_days,
            )
            if outcome["history_inserted"]:
                inserted_count += 1
            else:
                duplicate_count += 1
            if outcome["latest_updated"]:
                latest_updated_count += 1
        except ValidationError as exc:
            invalid_count += 1
            emit(
                "record_validation_failed",
                run_id=run_id,
                sequence=sequence,
                reason=str(exc),
            )
            if sequence is not None:
                failures.append({"itemIdentifier": sequence})
        except Exception as exc:
            emit(
                "record_processing_failed",
                run_id=run_id,
                sequence=sequence,
                error_type=type(exc).__name__,
            )
            if sequence is not None:
                failures.append({"itemIdentifier": sequence})

    emit(
        "batch_complete",
        run_id=run_id,
        total=len(records),
        history_inserted=inserted_count,
        history_duplicates=duplicate_count,
        latest_updated=latest_updated_count,
        invalid=invalid_count,
        records_with_nulled_fields=nulled_count,
        failed=len(failures),
    )
    emit_metrics(
        RecordsReceived=len(records),
        HistoryInserted=inserted_count,
        LatestUpdated=latest_updated_count,
        RecordsInvalid=invalid_count,
        RecordsFailed=len(failures),
    )
    return {"batchItemFailures": failures}


def lambda_handler(
    event: dict[str, Any], context: Any
) -> dict[str, list[dict[str, str]]]:
    """Lambda entry point invoked by the Kinesis Event Source Mapping."""
    records = event.get("Records", []) if isinstance(event, dict) else []
    run_id = getattr(context, "aws_request_id", None)
    if not records:
        emit("batch_empty", run_id=run_id)
        return {"batchItemFailures": []}

    history_table_name = os.environ["HISTORY_TABLE_NAME"]
    latest_table_name = os.environ["LATEST_TABLE_NAME"]
    dynamodb = _dynamodb_resource()
    return process_batch(
        records,
        dynamodb.Table(history_table_name),
        dynamodb.Table(latest_table_name),
        run_id=run_id,
        ttl_days=history_ttl_days(),
    )
