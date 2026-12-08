import json
import logging
import math
import os
import random
import time
import uuid
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from functools import lru_cache
from http.client import HTTPException, IncompleteRead
from urllib.error import HTTPError
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

BASE = "https://api-v3.mbta.com"
FIELDS = (
    "label latitude longitude bearing speed direction_id current_status "
    "current_stop_sequence occupancy_status revenue_status carriages"
).split()
HTTP_TIMEOUT_SECONDS = 4
HTTP_READ_WINDOW_SECONDS = 8
HTTP_ATTEMPT_MS = 12_000
# Reserve two 2s connect/3s read attempt windows and up to 6s for one SDK backoff.
AWS_CALL_MS = 17_000
KINESIS_CALL_MS = 6_000
DEADLINE_MARGIN_MS = 1_000
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_PAGES = 20
BATCH_SIZE = 40
RETRYABLE_HTTP = {429, 500, 502, 503, 504}
RETRYABLE_RECORD_ERRORS = {"ProvisionedThroughputExceededException", "InternalFailure"}
METRIC_NAMESPACE = "TheCloudersMBTA/Collector"

log = logging.getLogger(__name__)
log.setLevel(logging.INFO)


class CollectionError(RuntimeError):
    """An ingestion failure whose message is safe to log."""


def utc():
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def emit(event, **fields):
    log.info(json.dumps({"event": event, **fields}))


def emit_metrics(**counts):
    """Write one CloudWatch Embedded Metric Format line to stdout.

    Lambda forwards stdout to CloudWatch Logs unchanged, and CloudWatch extracts
    the counts as metrics without any API call or IAM permission.
    """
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
            },
            separators=(",", ":"),
        ),
        flush=True,
    )


def emit_outcome(succeeded, published=0, empty=False):
    # A successful poll can legitimately publish nothing, for example overnight
    # when no vehicles are in service. Alarms watch CollectionSucceeded instead.
    emit_metrics(
        CollectionSucceeded=int(succeeded),
        EmptyCollection=int(empty),
        RecordsPublished=published,
    )


def require_time(context, operation, budget_ms):
    if (
        context is not None
        and context.get_remaining_time_in_millis() < budget_ms + DEADLINE_MARGIN_MS
    ):
        raise CollectionError(f"Insufficient Lambda time for {operation}")


def safe_url(link, base=BASE, required_query=None):
    try:
        url = urlsplit(urljoin(base, link))
        if (url.scheme, url.netloc, url.path) != (
            "https",
            "api-v3.mbta.com",
            "/vehicles",
        ):
            raise ValueError
        query = [
            (name, value)
            for name, value in parse_qsl(url.query, keep_blank_values=True)
            if name.lower() != "api_key"
        ]
        for name, value in (required_query or {}).items():
            values = [current for param, current in query if param == name]
            if not values:
                query.append((name, value))
            elif values != [value]:
                raise ValueError
        return urlunsplit(
            (url.scheme, url.netloc, url.path, urlencode(sorted(query)), "")
        )
    except (ValueError, TypeError):
        raise CollectionError("Invalid vehicle pagination URL") from None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = build_opener(NoRedirect())


def retry_after_seconds(headers, status):
    now = time.time()
    waits = [0]
    retry_after = (headers.get("Retry-After") or "").strip()
    if retry_after:
        try:
            if retry_after.isascii() and retry_after.isdecimal():
                waits.append(int(retry_after))
            else:
                date = parsedate_to_datetime(retry_after)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=UTC)
                waits.append(date.timestamp() - now)
        except (ValueError, OverflowError, OSError):
            pass
    if status == 429:
        try:
            reset = float(headers.get("x-ratelimit-reset", ""))
            if math.isfinite(reset):
                waits.append(reset - now)
        except (ValueError, TypeError):
            pass
    return max(waits)


def read_response(response, deadline):
    if response.length is not None and response.length > MAX_RESPONSE_BYTES:
        raise CollectionError("MBTA response exceeds size limit")
    body = bytearray()
    while True:
        if time.monotonic() >= deadline:
            raise TimeoutError
        chunk = response.read1(min(64 * 1024, MAX_RESPONSE_BYTES + 1 - len(body)))
        if time.monotonic() >= deadline:
            raise TimeoutError
        if not chunk:
            if response.length:
                raise IncompleteRead(b"", response.length)
            return bytes(body)
        body.extend(chunk)
        if len(body) > MAX_RESPONSE_BYTES:
            raise CollectionError("MBTA response exceeds size limit")


def key_encodings(key):
    if (
        not isinstance(key, str)
        or not key
        or not key.isascii()
        or not key.isprintable()
        or " " in key
    ):
        raise CollectionError("Invalid MBTA API key format")
    return {
        form.encode("ascii")
        for form in (key, quote(key, safe=""), json.dumps(key)[1:-1])
    }


def request_vehicle_page(url, key, key_forms):
    headers = {"Accept": "application/vnd.api+json"}
    if key is not None:
        headers["x-api-key"] = key
    request = Request(url, headers=headers)
    deadline = time.monotonic() + HTTP_READ_WINDOW_SECONDS
    with OPENER.open(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        if response.status != 200:
            raise CollectionError(f"Unexpected MBTA HTTP {response.status}")
        body = read_response(response, deadline)
        if any(form in body for form in key_forms):
            raise CollectionError("MBTA response contains the request credential")
        return body, response.headers


def fetch(url, key, context=None):
    # Without a key the collector uses MBTA's anonymous quota.
    key_forms = key_encodings(key) if key is not None else set()
    url = safe_url(url)
    reserve_ms = HTTP_ATTEMPT_MS + AWS_CALL_MS
    for attempt in range(1, 4):
        require_time(context, "MBTA request and archive", reserve_ms)
        try:
            body, headers = request_vehicle_page(url, key, key_forms)
            remaining = headers.get("x-ratelimit-remaining", "")
            emit(
                "api_success",
                status=200,
                rate_remaining=int(remaining)
                if remaining.isascii() and remaining.isdecimal() and len(remaining) <= 9
                else None,
            )
            return body
        except HTTPError as error:
            with error:
                status = error.code
                if status not in RETRYABLE_HTTP:
                    raise CollectionError(f"MBTA HTTP {status}") from None
                wait = retry_after_seconds(error.headers, status)
        except (OSError, HTTPException):
            status, wait = "network", 0
        if attempt == 3:
            raise CollectionError(f"MBTA request exhausted retries ({status})")
        if wait > 5:
            raise CollectionError(f"MBTA retry deferred to the next poll ({status})")
        delay = max(wait, 2 ** (attempt - 1) + random.random())
        require_time(
            context, "MBTA retry and archive", reserve_ms + math.ceil(delay * 1000)
        )
        emit("api_retry", status=status, attempt=attempt, delay_seconds=round(delay, 3))
        time.sleep(delay)


def optional_object(value):
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    raise CollectionError("Expected JSON:API object")


def resource_identity(resource):
    if not isinstance(resource, dict):
        raise CollectionError("Invalid JSON:API resource")
    kind, resource_id = resource.get("type"), resource.get("id")
    if not all(isinstance(value, str) and value for value in (kind, resource_id)):
        raise CollectionError("Invalid JSON:API resource identity")
    return kind, resource_id


def relationship_id(relationships, name):
    ref = optional_object(relationships.get(name)).get("data")
    if ref is None:
        return None
    kind, resource_id = resource_identity(ref)
    if kind != name:
        raise CollectionError("Unexpected vehicle relationship type")
    return resource_id


def normalize(doc, collected_at):
    if (
        not isinstance(doc, dict)
        or not isinstance(doc.get("data"), list)
        or "errors" in doc
    ):
        raise CollectionError("Expected a JSON:API vehicle data array")
    related = doc.get("included", [])
    if not isinstance(related, list):
        raise CollectionError("Expected a JSON:API included array")
    included = {}
    for resource in related:
        identity = resource_identity(resource)
        if identity in included:
            raise CollectionError("Duplicate JSON:API included resource")
        included[identity] = optional_object(resource.get("attributes"))

    for resource in doc["data"]:
        kind, vehicle_id = resource_identity(resource)
        if kind != "vehicle":
            raise CollectionError("Expected a vehicle resource")
        attributes = optional_object(resource.get("attributes"))
        relationships = optional_object(resource.get("relationships"))
        payload = {
            "id": vehicle_id,
            **{field: attributes.get(field) for field in FIELDS},
        }
        # MBTA API versions can expose the status under either name.
        payload["revenue_status"] = attributes.get(
            "revenue_status", attributes.get("revenue")
        )
        for name in ("route", "trip", "stop"):
            payload[f"{name}_id"] = relationship_id(relationships, name)
        payload["route_name"] = included.get(("route", payload["route_id"]), {}).get(
            "long_name"
        )
        payload["trip_headsign"] = included.get(("trip", payload["trip_id"]), {}).get(
            "headsign"
        )
        payload["stop_name"] = included.get(("stop", payload["stop_id"]), {}).get(
            "name"
        )
        yield {
            "dataset": "vehicle",
            "collected_at": collected_at,
            "source_updated_at": attributes.get("updated_at"),
            "payload": payload,
        }


def next_link(doc):
    link = optional_object(doc.get("links")).get("next")
    if link is None:
        return None
    if isinstance(link, dict):
        link = link.get("href")
    if not isinstance(link, str) or not link.strip():
        raise CollectionError("Invalid JSON:API next link")
    return link


def failed_entries(result, entries):
    if not isinstance(result, dict):
        raise CollectionError("Unexpected Kinesis response")
    outcomes = result.get("Records")
    if not isinstance(outcomes, list) or len(outcomes) != len(entries):
        raise CollectionError("Unexpected Kinesis response length")
    pending = []
    for entry, outcome in zip(entries, outcomes):
        if not isinstance(outcome, dict):
            raise CollectionError("Unexpected Kinesis record outcome")
        if "ErrorCode" in outcome:
            code = outcome["ErrorCode"]
            if not isinstance(code, str) or code not in RETRYABLE_RECORD_ERRORS:
                raise CollectionError("Unexpected Kinesis record error code")
            pending.append(entry)
        elif not outcome.get("SequenceNumber") or not outcome.get("ShardId"):
            raise CollectionError("Missing Kinesis write acknowledgement")
    count = result.get("FailedRecordCount")
    if type(count) is not int or count != len(pending):
        raise CollectionError("Unexpected Kinesis failure count")
    return pending


def publish(client, stream, records, context=None, *, sleep=None, progress=None):
    """Write all records. progress["acknowledged"] counts those Kinesis confirmed,
    so a caller can report them even when a later write fails."""
    sleep = time.sleep if sleep is None else sleep
    progress = {"acknowledged": 0} if progress is None else progress
    entries = []
    for record in records:
        try:
            data = json.dumps(
                record, separators=(",", ":"), ensure_ascii=False, allow_nan=False
            ).encode("utf-8")
            key = record["payload"].get("route_id") or record["payload"]["id"]
            key_size = len(key.encode("utf-8"))
        except (ValueError, TypeError, AttributeError, KeyError):
            raise CollectionError("Cannot encode vehicle record") from None
        if len(data) > 100_000 or not 1 <= key_size <= 256:
            raise CollectionError("Vehicle record exceeds producer size limit")
        entries.append({"Data": data, "PartitionKey": key})

    for start in range(0, len(entries), BATCH_SIZE):
        pending = entries[start : start + BATCH_SIZE]
        for attempt in range(1, 5):
            require_time(context, "Kinesis write", KINESIS_CALL_MS)
            result = client.put_records(StreamName=stream, Records=pending)
            sent = len(pending)
            pending = failed_entries(result, pending)
            progress["acknowledged"] += sent - len(pending)
            if not pending:
                break
            emit(
                "kinesis_partial_failure",
                count=len(pending),
                batch_start=start,
                attempt=attempt,
            )
            if attempt == 4:
                raise CollectionError(
                    f"Kinesis rejected {len(pending)} records after retries"
                )
            delay = min(4, 2 ** (attempt - 1) + random.random())
            require_time(
                context, "Kinesis retry", KINESIS_CALL_MS + math.ceil(delay * 1000)
            )
            sleep(delay)
    return len(entries)


def collect(s3, kinesis, bucket, stream, key, routes, context=None, fetcher=fetch):
    scope = {
        "filter[route]": routes,
        "include": "route,trip,stop",
        "page[limit]": "100",
    }
    url = BASE + "/vehicles?" + urlencode({**scope, "page[offset]": 0})
    seen = set()
    count = pages = 0
    run_id = getattr(context, "aws_request_id", None) or uuid.uuid4().hex
    link = url
    while link is not None:
        stage, raw_key = "pagination", None
        progress = {"acknowledged": 0}
        try:
            url = safe_url(link, url, scope)
            if url in seen or pages >= MAX_PAGES:
                raise CollectionError("Vehicle pagination loop or page limit exceeded")
            seen.add(url)
            stage = "fetch"
            collected = utc()
            body = fetcher(url, key, context)
            stage = "archive"
            stamp = datetime.fromisoformat(collected)
            raw_key = f"raw/vehicle/{stamp:%Y/%m/%d/%H}/vehicle_{stamp:%H%M%S}_{run_id}_{pages:03d}.json"
            require_time(context, "S3 archive", AWS_CALL_MS)
            s3.put_object(
                Bucket=bucket,
                Key=raw_key,
                Body=body,
                ContentType="application/json",
                Metadata={"collected-at": collected},
            )
            emit(
                "raw_saved",
                run_id=run_id,
                page=pages,
                key=raw_key,
                bytes=len(body),
                collected_at=collected,
            )
            stage = "normalize"
            require_time(context, "vehicle normalization", DEADLINE_MARGIN_MS)
            doc = json.loads(body)
            records = list(normalize(doc, collected))
            stage = "publish"
            published = publish(kinesis, stream, records, context, progress=progress)
            emit(
                "page_complete",
                run_id=run_id,
                page=pages,
                key=raw_key,
                published=published,
            )
            count += published
            pages += 1
            stage = "pagination"
            link = next_link(doc)
        except Exception as error:
            reason = (
                str(error) if isinstance(error, CollectionError) else "Operation failed"
            )
            # Completed pages are already in count; only a failing page adds to it.
            partial = progress["acknowledged"] if stage == "publish" else 0
            emit(
                "collection_failed",
                stage=stage,
                reason=reason,
                run_id=run_id,
                key=raw_key,
                pages_completed=pages,
                records_on_completed_pages=count,
                records_acknowledged_on_failed_page=partial,
            )
            emit_outcome(False, count + partial)
            raise CollectionError(f"Collector {stage}: {reason}") from None
    emit(
        "collection_complete",
        dataset="vehicle",
        pages=pages,
        published=count,
        empty=count == 0,
        run_id=run_id,
    )
    emit_outcome(True, count, empty=count == 0)
    return {"pages": pages, "published": count}


@lru_cache(maxsize=3)
def aws_client(service):
    import boto3
    from botocore.config import Config

    # A lost Kinesis response leaves the entire batch's delivery uncertain.
    attempts = 1 if service == "kinesis" else 2
    config = Config(
        connect_timeout=2,
        read_timeout=3,
        retries={"mode": "standard", "total_max_attempts": attempts},
    )
    return boto3.client(service, config=config)


def lambda_handler(event, context):
    stage = "configuration"
    try:
        bucket = os.environ["RAW_BUCKET"]
        stream = os.environ["STREAM_NAME"]
        routes = os.environ["ROUTE_IDS"]
        if not all(routes.split(",")) or any(char.isspace() for char in routes):
            raise CollectionError(
                "ROUTE_IDS must contain nonempty route IDs without whitespace"
            )
        # An empty parameter name selects MBTA's anonymous quota (20 requests/min).
        parameter = os.environ["API_KEY_PARAMETER"]
        ssm, s3, kinesis = (aws_client(service) for service in ("ssm", "s3", "kinesis"))
        key = None
        if parameter:
            stage = "ssm"
            require_time(context, "SSM parameter read", AWS_CALL_MS)
            result = ssm.get_parameter(Name=parameter, WithDecryption=True)["Parameter"]
            if result["Type"] != "SecureString":
                raise CollectionError("API key parameter must be a SecureString")
            key = result["Value"]
        else:
            emit("api_key_not_configured", quota="anonymous")
    except Exception as error:
        reason = (
            str(error) if isinstance(error, CollectionError) else "Operation failed"
        )
        emit(
            "collection_failed",
            stage=stage,
            reason=reason,
            run_id=getattr(context, "aws_request_id", None),
        )
        emit_outcome(False)
        raise CollectionError(f"Collector {stage}: {reason}") from None
    return collect(s3, kinesis, bucket, stream, key, routes, context)
