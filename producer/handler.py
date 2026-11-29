import json, logging, os, time, random, uuid
from datetime import datetime, timezone
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.parse import urlencode, urljoin, urlsplit, parse_qsl, urlunsplit
from urllib.error import HTTPError, URLError

BASE = "https://api-v3.mbta.com"
FIELDS = ("label latitude longitude bearing speed direction_id current_status "
          "current_stop_sequence occupancy_status revenue_status carriages").split()
log = logging.getLogger()
log.setLevel(logging.INFO)

def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

def emit(event, **fields):
    log.info(json.dumps({"event": event, **fields}, ensure_ascii=False))

def safe_url(link):
    p = urlsplit(urljoin(BASE, link))
    if p.scheme != "https" or p.netloc != "api-v3.mbta.com" or p.path != "/vehicles":
        raise ValueError("Unexpected pagination URL")
    q = urlencode([(k,v) for k,v in parse_qsl(p.query) if k.lower() != "api_key"])
    return urlunsplit((p.scheme,p.netloc,p.path,q,""))

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

OPENER = build_opener(NoRedirect())

def fetch(url, key, context=None):
    for attempt in range(3):
        if context and context.get_remaining_time_in_millis() < 11000:
            raise TimeoutError("Insufficient Lambda execution time")
        try:
            req = Request(safe_url(url), headers={"x-api-key": key, "Accept": "application/vnd.api+json"})
            with OPENER.open(req, timeout=8) as r:
                body = r.read()
                emit("api_success", status=r.status, rate_remaining=r.headers.get("x-ratelimit-remaining"))
                return body
        except HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504):
                emit("api_failure", status=e.code)
                raise RuntimeError(f"MBTA HTTP {e.code}") from None
            delay = min(5, 2**attempt + random.random())
            if e.code == 429:
                try:
                    wait = max(0, float(e.headers.get("x-ratelimit-reset", 0))-time.time())
                    retry_after = e.headers.get("Retry-After")
                    if retry_after and retry_after.isdigit():
                        wait = max(wait, int(retry_after))
                    if wait > 5:
                        raise RuntimeError("MBTA rate limit: defer to next scheduled run")
                    delay = max(delay, wait)
                except ValueError:
                    pass
            emit("api_retry", status=e.code, attempt=attempt+1)
        except (URLError, TimeoutError):
            delay = min(5, 2**attempt+random.random())
            emit("api_retry", status="network", attempt=attempt+1)
        if attempt < 2:
            time.sleep(delay)
    raise RuntimeError("MBTA request failed after bounded retries")

def relationship_id(resource, name):
    ref = ((resource.get("relationships") or {}).get(name) or {}).get("data")
    return ref.get("id") if isinstance(ref, dict) else None

def normalize(doc, collected_at):
    if not isinstance(doc.get("data"), list):
        raise ValueError("Missing JSON:API data array")
    included = {(r["type"],r["id"]): r.get("attributes") or {}
                for r in doc.get("included", [])}
    for r in doc["data"]:
        if r.get("type") != "vehicle" or not r.get("id"):
            raise ValueError("Invalid vehicle resource")
        a = r.get("attributes") or {}
        p = {"id":r["id"], **{f:a.get(f) for f in FIELDS}}
        for name in ("route","trip","stop"):
            p[name+"_id"] = relationship_id(r,name)
        p["route_name"] = included.get(("route",p["route_id"]),{}).get("long_name")
        p["trip_headsign"] = included.get(("trip",p["trip_id"]),{}).get("headsign")
        p["stop_name"] = included.get(("stop",p["stop_id"]),{}).get("name")
        yield {"dataset":"vehicle","collected_at":collected_at,
               "source_updated_at":a.get("updated_at"),"payload":p}

def publish(client, stream, records, sleep=time.sleep):
    # Conservative batch caps well below service request byte limits.
    entries = []
    for r in records:
        data = json.dumps(r, separators=(",",":"), ensure_ascii=False, allow_nan=False).encode()
        key = r["payload"].get("route_id") or r["payload"]["id"]
        if len(data) > 100_000 or len(key.encode()) > 256:
            raise ValueError("Record exceeds starter safety limit")
        entries.append({"Data":data,"PartitionKey":key})
    for start in range(0,len(entries),40):
        pending = entries[start:start+40]
        for attempt in range(4):
            result = client.put_records(StreamName=stream, Records=pending)
            outcomes = result["Records"]
            if len(outcomes) != len(pending):
                raise RuntimeError("Unexpected Kinesis response length")
            pending = [entry for entry,outcome in zip(pending,outcomes) if outcome.get("ErrorCode")]
            if not pending:
                break
            emit("kinesis_partial_failure", count=len(pending), attempt=attempt+1)
            if attempt < 3:
                sleep(min(4, 2**attempt + random.random()))
        if pending:
            raise RuntimeError(f"Kinesis rejected {len(pending)} records after retries")
    return len(entries)

def collect(s3, kinesis, bucket, stream, key, routes, context=None, fetcher=fetch):
    url = BASE+"/vehicles?"+urlencode({"filter[route]":routes, "include":"route,trip,stop",
                                       "page[limit]":100})
    seen = set()
    count = pages = 0
    run_id = getattr(context,"aws_request_id",None) or uuid.uuid4().hex
    while url:
        url = safe_url(url)
        if url in seen or pages >= 20:
            raise RuntimeError("Pagination loop or page limit exceeded")
        seen.add(url)
        collected = utc()
        body = fetcher(url,key,context)
        stamp = datetime.fromisoformat(collected.replace("Z","+00:00"))
        raw_key = f"raw/vehicle/{stamp:%Y/%m/%d/%H}/vehicle_{stamp:%H%M%S}_{run_id}_{pages:03d}.json"
        s3.put_object(Bucket=bucket, Key=raw_key, Body=body, ContentType="application/json")
        emit("raw_saved", key=raw_key, bytes=len(body))
        doc = json.loads(body)
        records = list(normalize(doc,collected))
        count += publish(kinesis,stream,records)
        pages += 1
        nxt = (doc.get("links") or {}).get("next")
        url = urljoin(url,nxt) if nxt else None
    emit("collection_complete", dataset="vehicle", pages=pages, published=count, run_id=run_id)
    return {"pages":pages,"published":count}

def lambda_handler(event, context):
    import boto3
    # Do not log event or parameter value.
    key = boto3.client("ssm").get_parameter(Name=os.environ["API_KEY_PARAMETER"],WithDecryption=True)["Parameter"]["Value"]
    return collect(boto3.client("s3"),boto3.client("kinesis"),
                   os.environ["RAW_BUCKET"],os.environ["STREAM_NAME"],
                   key,os.environ["ROUTE_IDS"],context)
