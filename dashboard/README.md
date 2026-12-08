# Dashboard (Member 3)

A one-page Streamlit dashboard about live MBTA vehicles, with a dark theme. It shows what is happening on the network and what to do about it.

The page opens with a short intro that says what the dashboard does and lists the four questions it answers, in page order. Every number has a one-line definition under it. From top to bottom:

1. **What is wrong right now?** A headline with the worst problem, and four live numbers: vehicles, routes, share moving, and the age of the newest position.
2. **Where is everything?** A map with each vehicle's trail and bunched pairs ringed in orange, next to a live stream of events (arrived, departed, entered or left service, bunching, crowding).
3. **How well is it running?** A scorecard of six measures against targets.
4. **What should we do?** The top three actions, ranked by impact.

The detail is in five **Dig deeper** sections, closed by default: uneven spacing and bunching, slow zones, fleet and crowding, a table of every vehicle, and how every number is calculated.

How the data gets from the MBTA through the AWS pipeline to this page is explained in the project report, not on the dashboard.

**How fresh it is.** A background thread ([feed.py](feed.py)) feeds the real-time engine whether or not anyone is watching, and the page redraws every **2 s**:

| Mode | When | New data every |
| --- | --- | --- |
| Push stream | `MBTA_API_KEY` is set | as it happens (the MBTA pushes each change; a snapshot is taken every 2 s) |
| Polling | no key | 4 s (15 calls a minute; the anonymous limit is 20) |
| DynamoDB | `SOURCE=dynamodb` | 10 s (the table itself changes once a minute, when M1's collector runs) |

A free MBTA API key, from the MBTA V3 API portal, turns on the push stream. Without one, the newest data on screen is at most about 6 s behind the API.

## Run

From the repository root, with Python 3.12:

```sh
python -m pip install -r dashboard/requirements.txt
streamlit run dashboard/app.py
```

This reads the MBTA API directly, so it works without AWS. Use it for local demos.

## Read from the AWS pipeline

Point it at Member 2's latest-state table (needs AWS credentials with read access). A profile signed in with `aws login`, such as `mbta-aws`, needs the `boto3[crt]` extra, which [requirements.txt](requirements.txt) installs:

```powershell
$env:SOURCE = "dynamodb"
$env:AWS_PROFILE = "mbta-aws"
streamlit run dashboard/app.py
```

Only `SOURCE=dynamodb` shows data that went through the AWS pipeline. Direct `mbta` mode shows a warning banner, because it bypasses AWS and is not evidence that the pipeline works.

| Variable | Default | Meaning |
| --- | --- | --- |
| `SOURCE` | `mbta` | `mbta` or `dynamodb` |
| `DYNAMODB_TABLE` | `theclouders-mbta-m2-dev-latest` | Table to scan |
| `AWS_REGION` | `ap-southeast-2` | Region of the table |
| `FRESH_MINUTES` | `10` | Hide vehicles not updated within this many minutes |
| `MBTA_API_KEY` | (none) | Optional MBTA key. Turns on the push stream in `mbta` mode |
| `ROUTE_IDS` | (all routes) | `mbta` mode only: comma-separated routes, such as `Red,Orange,1`, to match the collector's routes when comparing counts |

The dashboard role needs only `dynamodb:Scan` on the `latest` table.

### When the data is not current

| What you see | Meaning |
| --- | --- |
| Badge **LIVE** | The data was collected less than 3 minutes ago |
| Badge **RECONNECTING** | The last refresh failed. The page keeps the recent data and shows the error |
| Badge **STALE** and a warning | The newest data is more than 3 minutes old, for example because the collector schedule is off. The page then gives no verdict and no suggestions |
| *No vehicles right now* | The source answered, with no vehicle that can be shown |
| *N row(s) not shown* | Rows without a usable vehicle id, position or capture time |

A value of the wrong type or outside its range, such as a latitude of 999, is treated as missing.

## Files

- [app.py](app.py) starts the background feed and redraws the page every 2 s.
- [page_live.py](page_live.py) is the dashboard page; [ui.py](ui.py) holds its colours and styles.
- [business.py](business.py) holds the scorecard metrics and their targets; [insights.py](insights.py) holds bunching, crowding and data-quality analysis. Both are pure pandas.
- [realtime.py](realtime.py) is the real-time engine: snapshot diffs into events, GPS speed, and trails.
- [feed.py](feed.py) is the background feed: push stream, polling or DynamoDB.
- [data_sources.py](data_sources.py) loads data from either source and flattens it into the same rows.
- [../.streamlit/config.toml](../.streamlit/config.toml) sets the dark theme. Run from the repository root so Streamlit picks it up.

Tests:

- [../tests/test_dashboard.py](../tests/test_dashboard.py) checks that a `latest` item from [docs/member3_handover.md](../docs/member3_handover.md) becomes a correct row.
- [../tests/test_dashboard_insights.py](../tests/test_dashboard_insights.py) checks bunching, crowding, mode and data age on hand-made vehicles.
- [../tests/test_dashboard_realtime.py](../tests/test_dashboard_realtime.py) checks events, GPS speed, trails, and which vehicles count as held at a stop, on hand-made snapshots.
- [../tests/test_dashboard_business.py](../tests/test_dashboard_business.py) checks excess wait, slow zones and target status.

The last three need pandas, so they are skipped where it is not installed. CI installs it.
