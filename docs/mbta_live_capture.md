# MBTA live vehicle capture

One anonymous HTTPS request on 30 November 2026 measured the first `/vehicles` page for `Red,Orange,1` with `include=route,trip,stop`, `page[limit]=100`, and `page[offset]=0`. The request began at `02:35:32.005Z` and received HTTP 200 at `02:35:33.604Z`. This was a single snapshot with the default revenue filter. Repeat with the project key to verify its version and quota. [MBTA Vehicle API](https://api-v3.mbta.com/docs/swagger/index.html) · [MBTA V3 API portal](https://api-v3.mbta.com/)

## Observed records and sizes

- **32 distinct vehicles** across the Red Line (15), Orange Line (10), and route 1 (7). The page advertised no next link. Its raw body occupied **63,896 bytes** (62.4 KiB). The normalized JSON observations occupied **520, 1,001, and 1,022 bytes** at minimum, median, and maximum, before Base64 transport and Kinesis metadata.
- All 32 had latitude, longitude, label, direction, current status, and current stop sequence. Status counts were 16 stopped, 10 incoming, and six in transit.
- All 32 had null `speed`. `occupancy_status` was null for 25 and `bearing` was null for two. All 32 included a `carriages` array. Seven arrays were empty and 25 held six entries. Carriage fields included `label`, `occupancy_status`, and `occupancy_percentage`.
- All 32 supplied `attributes.revenue` as `REVENUE`. All omitted `attributes.revenue_status`. The collector accepts either source field and publishes the existing `payload.revenue_status` key.
- Every vehicle linked to a route, trip, and stop, and every link resolved in the page's `included` array. It held 3 routes, 32 trips, and 32 stops. All 32 normalized records received the route name, trip headsign, and stop name. Consumers should still handle missing linkage and missing enrichment.
- All 32 source timestamps were offset-aware and carried `-05:00`. Converted to UTC, the range was `02:28:25Z` to `02:35:30Z`. At receipt their age ranged from 3.604 to 428.604 seconds, with a median of 21.604 seconds. Use the source instant for freshness and the collector's UTC request timestamp for capture identity.

## Rate limits

The response advertised `x-ratelimit-limit: 20`, `x-ratelimit-remaining: 19`, and `x-ratelimit-reset: 1796006160` (`02:36:00Z`). MBTA lists 20 requests per minute without a key and 1,000 per minute by default with a valid key. The keyed quota and version remain unverified. Each page and retry can consume quota. A normal one-page poll every minute would make one request per minute. If the capture returns 429, wait for the indicated `Retry-After` or reset time before retrying. The capture makes one attempt. [MBTA best practices](https://www.mbta.com/developers/v3-api/best-practices)

## Run a keyed capture locally

From an interactive terminal at the repository root, use the project's Python 3.12 environment.

```powershell
python capture_vehicle.py
```

Enter the project key at the hidden prompt. The script sends it in the HTTPS `x-api-key` header. It makes one request, disallows redirects, limits the response to 4 MiB, and rejects a body containing the credential. On success it writes the raw page and aggregate report to `sample_data/mbta_vehicles_response.live.json` and `sample_data/mbta_vehicles_summary.live.json`. Both paths are ignored by Git and reused on the next keyed capture. Keep any copies private. An empty page is valid. A 401 or 403 calls for checking the key. Use `--anonymous` for the public quota and the separate `*.anonymous.live.json` outputs.
