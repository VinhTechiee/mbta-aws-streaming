"""Capture one MBTA vehicle page and write an aggregate summary locally."""

import argparse
import getpass
import json
import sys
import warnings
from collections import Counter
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from statistics import median
from urllib.error import HTTPError
from urllib.parse import urlencode

from producer.handler import (
    BASE,
    FIELDS,
    CollectionError,
    key_encodings,
    next_link,
    normalize,
    request_vehicle_page,
    retry_after_seconds,
    safe_url,
    utc,
)

QUERY = {
    "filter[route]": "Red,Orange,1",
    "include": "route,trip,stop",
    "page[limit]": 100,
    "page[offset]": 0,
}
RATE_HEADERS = ("x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset")


def has_interactive_input():
    if not sys.stdin.isatty():
        return False
    if sys.platform != "win32":
        return True
    # Windows also reports NUL as a character device. Require a console handle.
    import ctypes
    import msvcrt
    from ctypes import wintypes

    handle = wintypes.HANDLE(msvcrt.get_osfhandle(sys.stdin.fileno()))
    mode = wintypes.DWORD()
    return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))


def attribute_summary(vehicles):
    attributes = [vehicle.get("attributes") or {} for vehicle in vehicles]
    fields = set(FIELDS) | {"updated_at"}
    fields.update(field for attrs in attributes for field in attrs)
    summary = {}
    for field in sorted(fields):
        types = Counter(
            type(attrs[field]).__name__
            for attrs in attributes
            if attrs.get(field) is not None
        )
        summary[field] = {
            "missing": sum(field not in attrs for attrs in attributes),
            "null": sum(
                field in attrs and attrs[field] is None for attrs in attributes
            ),
            "types": types,
        }
    return summary


def relationship_summary(vehicles, records, included):
    summary = {}
    for name, enrichment in (
        ("route", "route_name"),
        ("trip", "trip_headsign"),
        ("stop", "stop_name"),
    ):
        counts = dict.fromkeys(
            ("missing", "null", "linked", "included_match", "enriched"), 0
        )
        for vehicle, record in zip(vehicles, records, strict=True):
            relation = (vehicle.get("relationships") or {}).get(name)
            if relation is None or "data" not in relation:
                counts["missing"] += 1
            elif relation["data"] is None:
                counts["null"] += 1
            else:
                counts["linked"] += 1
                identity = (name, record["payload"][f"{name}_id"])
                counts["included_match"] += identity in included
                counts["enriched"] += record["payload"][enrichment] is not None
        summary[name] = counts
    return summary


def timestamp_summary(records, received_at):
    timestamps = []
    source_offsets = Counter()
    invalid = 0
    for record in records:
        source = record["source_updated_at"]
        if source is None:
            continue
        try:
            stamp = datetime.fromisoformat(source)
            if stamp.utcoffset() is None:
                raise ValueError
        except (TypeError, ValueError):
            invalid += 1
        else:
            source_offsets[stamp.strftime("%z")] += 1
            timestamps.append(stamp.astimezone(UTC))
    received = datetime.fromisoformat(received_at)
    ages = [(received - stamp).total_seconds() for stamp in timestamps]
    return {
        "valid_with_offset": len(timestamps),
        "invalid_or_naive": invalid,
        "missing_or_null": len(records) - len(timestamps) - invalid,
        "source_offsets": source_offsets,
        "earliest_utc": min(timestamps).isoformat() if timestamps else None,
        "latest_utc": max(timestamps).isoformat() if timestamps else None,
        "age_at_receipt_seconds": [min(ages), median(ages), max(ages)]
        if ages
        else None,
        "future_at_receipt": sum(age < 0 for age in ages),
    }


def summarize(body, collected_at, received_at, headers, anonymous):
    document = json.loads(body)
    records = list(normalize(document, collected_at))
    vehicles = document["data"]
    included = {(item["type"], item["id"]) for item in document.get("included", [])}
    sizes = [
        len(
            json.dumps(
                record, separators=(",", ":"), ensure_ascii=False, allow_nan=False
            ).encode("utf-8")
        )
        for record in records
    ]
    rate = {}
    for name in RATE_HEADERS:
        value = headers.get(name, "").strip()
        rate[name] = (
            int(value)
            if value.isascii() and value.isdecimal() and len(value) <= 12
            else None
        )
    return {
        "auth": "anonymous" if anonymous else "api_key",
        "query": QUERY,
        "collected_at": collected_at,
        "received_at": received_at,
        "http_status": 200,
        "body_bytes": len(body),
        "next_page_advertised": next_link(document) is not None,
        "vehicle_count": len(vehicles),
        "unique_vehicle_ids": len({record["payload"]["id"] for record in records}),
        "normalized_count": len(records),
        "normalized_record_bytes": [min(sizes), median(sizes), max(sizes)]
        if sizes
        else None,
        "included_by_type": Counter(kind for kind, _ in sorted(included)),
        "attributes": attribute_summary(vehicles),
        "relationships": relationship_summary(vehicles, records, included),
        "timestamps": timestamp_summary(records, received_at),
        "rate_headers": rate,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--anonymous", action="store_true", help="use the public MBTA quota"
    )
    args = parser.parse_args()
    try:
        key = None
        if not args.anonymous:
            if not has_interactive_input():
                raise CollectionError(
                    "Run in an interactive terminal for hidden key input"
                )
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                key = getpass.getpass("MBTA API key: ")
        forms = key_encodings(key) if key is not None else ()
        url = safe_url(BASE + "/vehicles?" + urlencode(QUERY))
        collected_at = utc()
        body, headers = request_vehicle_page(url, key, forms)
        report = summarize(body, collected_at, utc(), headers, args.anonymous)
    except HTTPError as error:
        with error:
            wait = retry_after_seconds(error.headers, error.code)
            parser.exit(
                1, f"MBTA HTTP {error.code}. Retry delay indicated: {wait:.0f}s.\n"
            )
    except (getpass.GetPassWarning, EOFError):
        parser.exit(1, "Hidden input is unavailable. Use an interactive terminal.\n")
    except CollectionError as error:
        parser.exit(1, f"{error}\n")
    except (OSError, HTTPException, ValueError):
        parser.exit(1, "The MBTA request or response validation failed.\n")

    directory = Path(__file__).parent / "sample_data"
    suffix = ".anonymous.live.json" if args.anonymous else ".live.json"
    raw_path = directory / ("mbta_vehicles_response" + suffix)
    summary_path = directory / ("mbta_vehicles_summary" + suffix)
    raw_path.write_bytes(body)
    summary_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"Saved {len(body)} bytes and {report['vehicle_count']} vehicles to {raw_path}"
    )
    print(f"Saved aggregate measurements to {summary_path}")


if __name__ == "__main__":
    main()
