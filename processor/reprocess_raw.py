"""Replay archived MBTA raw responses from S3 into Member 2 DynamoDB tables."""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime
from typing import Any

from processor.dynamo_writer import write_vehicle_observation
from processor.validator import format_utc_millis, validate_and_parse_envelope
from producer.handler import normalize

log = logging.getLogger(__name__)

# Any of these means the replay is incomplete.
PROBLEM_COUNTS = ("files_failed", "files_without_capture_time", "records_failed")


def _resolve_collected_at(
    obj_response: dict[str, Any],
    obj_meta: dict[str, Any],
    approximate_time: bool = False,
) -> str | None:
    """Return the capture time the collector stored in the 'collected-at' metadata.

    It is part of the history key. Without it the original identity is unknown, so
    return None unless the operator accepts the S3 upload time instead. The time of
    the replay itself is never used.
    """
    collected_at = (obj_response.get("Metadata") or {}).get("collected-at")
    if isinstance(collected_at, str) and collected_at.strip():
        return collected_at.strip()
    last_modified = obj_response.get("LastModified") or obj_meta.get("LastModified")
    if approximate_time and isinstance(last_modified, datetime):
        return format_utc_millis(last_modified)
    return None


def reprocess_raw_prefix(
    *,
    bucket: str,
    prefix: str,
    history_table: Any,
    latest_table: Any,
    s3_client: Any,
    dry_run: bool = False,
    history_ttl_days: int | None = None,
    approximate_time: bool = False,
) -> dict[str, int]:
    """Read archived raw JSON:API pages from S3 and replay idempotently to DynamoDB.

    An object that cannot be read or parsed is counted in files_failed, and one
    without a capture time in files_without_capture_time. Both are skipped, so one
    bad page does not stop the replay.
    """
    stats = {
        "files_scanned": 0,
        "files_failed": 0,
        "files_without_capture_time": 0,
        "records_seen": 0,
        "records_written": 0,
        "records_would_write": 0,
        "history_duplicates": 0,
        "records_failed": 0,
    }
    paginator = s3_client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj_meta in page.get("Contents", []):
            key = obj_meta["Key"]
            if not key.endswith(".json"):
                continue
            stats["files_scanned"] += 1
            try:
                response = s3_client.get_object(Bucket=bucket, Key=key)
                doc = json.loads(response["Body"].read().decode("utf-8"))
                collected_at = _resolve_collected_at(
                    response, obj_meta, approximate_time
                )
                if collected_at is None:
                    stats["files_without_capture_time"] += 1
                    log.warning("Skipped %s: no collected-at metadata", key)
                    continue
                envelopes = list(normalize(doc, collected_at))
            except Exception:
                stats["files_failed"] += 1
                log.exception("Skipped unreadable raw object %s", key)
                continue
            for envelope in envelopes:
                stats["records_seen"] += 1
                try:
                    normalized = validate_and_parse_envelope(envelope)
                    if dry_run:
                        stats["records_would_write"] += 1
                        continue
                    outcome = write_vehicle_observation(
                        history_table,
                        latest_table,
                        normalized,
                        history_ttl_days=history_ttl_days,
                    )
                    if outcome["history_inserted"]:
                        stats["records_written"] += 1
                    else:
                        stats["history_duplicates"] += 1
                except Exception:
                    stats["records_failed"] += 1
                    log.exception("Failed to reprocess record from %s", key)
    return stats


def main() -> None:
    import boto3

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bucket", required=True, help="M1 raw archive S3 bucket")
    parser.add_argument(
        "--prefix",
        default="raw/vehicle/",
        help="S3 prefix to replay (for example raw/vehicle/2026/12/01/)",
    )
    parser.add_argument("--history-table", required=True)
    parser.add_argument("--latest-table", required=True)
    parser.add_argument("--region", default="ap-southeast-2")
    parser.add_argument(
        "--history-ttl-days",
        type=int,
        default=7,
        help="days after collected_at before history items expire; 0 keeps them",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--approximate-time",
        action="store_true",
        help="replay objects without collected-at metadata using their S3 upload "
        "time; this can add history rows beside the originals",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    s3_client = boto3.client("s3", region_name=args.region)
    dynamodb = boto3.resource("dynamodb", region_name=args.region)
    summary = reprocess_raw_prefix(
        bucket=args.bucket,
        prefix=args.prefix,
        history_table=dynamodb.Table(args.history_table),
        latest_table=dynamodb.Table(args.latest_table),
        s3_client=s3_client,
        dry_run=args.dry_run,
        history_ttl_days=args.history_ttl_days or None,
        approximate_time=args.approximate_time,
    )
    print(json.dumps(summary, indent=2))
    if any(summary[name] for name in PROBLEM_COUNTS):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
