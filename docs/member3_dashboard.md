# Member 3: dashboard and monitoring

This page records what Member 3 built, how it connects to Member 1 and Member 2, and how to check it.

## What was built

| Part | Where | What it does |
| --- | --- | --- |
| Live dashboard | [dashboard/](../dashboard/) | One-page Streamlit dashboard with a dark theme. It shows what is happening on the network and what to do about it: a headline, live numbers, a map with a live event stream, a scorecard against targets, and ranked actions. A background feed brings in data every 2–4 s, and the screen redraws every 2 s. |
| Cloud monitoring | [monitoring/](../monitoring/) | CloudFormation for one CloudWatch dashboard, six alarms, and the SNS topic they notify. |
| Test | [tests/test_dashboard.py](../tests/test_dashboard.py) | Checks that a DynamoDB `latest` item becomes a correct dashboard row. |

```text
MBTA API → M1 collector Lambda → Kinesis → M2 consumer Lambda → DynamoDB latest table → M3 dashboard
                    └──────────── CloudWatch metrics ─────────────┘→ M3 CloudWatch dashboard + alarms
```

## Dashboard

The dashboard is one page, for someone who runs the service, not someone who builds it. How the data gets from the MBTA through the AWS pipeline to this page is explained in the project report, not on the dashboard.

The page opens with a short intro that says what the dashboard does and lists the four questions it answers, in the order it answers them: what is wrong right now, where is everything, how well is it running, and what should we do. Each section heading is one of those questions. Every number has a one-line plain-language definition under it, and every scorecard measure shows exactly how it is calculated on hover. From top to bottom:

1. **Headline.** The worst problem right now, in one sentence. For example, on a test at about 05:00 in Boston: *"Buses run at only 12 km/h between stops, and 6 zones are slower still."*
2. **Four live numbers:** vehicles on the road, routes running, share moving, and how old the newest position is. If that last one keeps growing, the feed has stopped.
3. **Map and event stream.** Each vehicle is drawn in its line colour with its path over the last few minutes, and bunched pairs are ringed in orange. Next to the map is a live stream of events, found by comparing each snapshot with the one before: 🛑 arrived, 🚀 departed, 🟢 entered service, ⚫ left service, 🧲 bunching formed, 👥 crowding changed. On a late-night test, each snapshot produced 40–70 events.
4. **Scorecard.** Six metrics, each with a small live trend line and a status (✅ on target, ⚠️ watch, 🔴 action needed):

   | Metric | How it is measured | Target |
   | --- | --- | --- |
   | Vehicles held at a stop | Share of buses and trains seen arriving at a stop that are still there more than 3 minutes later | ≤ 5% |
   | Moving vehicles in a bunch | Share of moving vehicles in a pair under 250 m apart | ≤ 5% |
   | Bus running speed | Median GPS speed of buses moving between stops | ≥ 12 km/h |
   | Vehicles crowded | Share of vehicles reporting load that are at standing room or worse | ≤ 10% |
   | Routes running a single vehicle | Share of active routes with one vehicle | ≤ 30% |
   | Positions under 60 s old | Data freshness | ≥ 95% |

   The targets are working assumptions for the demo, kept in one place: `TARGETS` in [dashboard/business.py](../dashboard/business.py).
5. **Actions, ranked by impact.** Up to three cards, each with what to do, why, and the expected gain. They are built from the live numbers:
   - **Find out what is holding vehicles at stops**, naming each one, its stop, and how long it has stood there.
   - **Even out spacing** on the worst routes, when there are enough vehicles to measure it. The gain is how much average wait drops if the route reaches target, e.g. "cuts their average wait by up to 48%".
   - **Bus priority in slow zones** (bus lanes, signal priority). The gain is minutes saved per km by reaching 12 km/h.
   - **Add capacity** where it's crowded, or **right-size service** where seats sit empty (overnight, midday).
   - **Fix stale GPS**, and **protect single-vehicle routes**.
6. **Dig deeper.** Five sections, closed by default. A closed section is not built at all, so it costs nothing on each refresh.
   - **Uneven spacing and bunching:** how much longer riders wait than with even spacing, for each route direction with 3 or more vehicles (named by destination, e.g. "bus 111 to Haymarket"). The worst one is explained in a sentence built from live data, e.g. "Its 3 buses are at stops 10, 19 and 22, so the gaps between them are 9 and 3 stops. Evenly spaced, every gap would be about 6 stops", and drawn as two rows of dots with each gap labelled. Then a table of bunched pairs.
   - **Slow zones:** a dark map of 500 m zones, where bigger and brighter means slower, and a table of the slowest zones with minutes per km saved at target speed.
   - **Fleet and crowding:** moving vs. stopped by mode, the 10 busiest routes, and how full the vehicles are.
   - **Every vehicle:** a table with a route filter, including how long each vehicle has been standing at its stop.
   - **How every number is calculated, and its limits.**

**Vehicles held at a stop, explained.** The real-time engine remembers when it saw each vehicle arrive at a stop: moving in one snapshot, stopped in the next. A vehicle still standing there more than 3 minutes later counts as held. A vehicle on a layover at the end of a line is not counted, because it starts a new trip there (its stop sequence changes) instead of arriving. A vehicle that was already standing when the dashboard started isn't counted either. Commuter rail and ferries are left out, because long station stops are normal for them. The measure has a value at any hour, 3 minutes after the dashboard starts. In a 4-minute check at about 04:40 in Boston, almost every vehicle that stood still for over 3 minutes was on a layover at the start of a trip, which is why layovers are left out. On a later run, 0.8% of buses and trains were held.

This card replaced **excess wait from uneven spacing**, which needs 3 or more vehicles on one route in the same direction. That is rare outside Boston's daytime, so the card showed "n/a" in most demos. Excess wait is still measured in *Dig deeper* and still drives the "even out spacing" action when there is enough data.

**Excess wait, explained.** A rider who turns up at a random time waits on average H/2 × (1 + CV²), where H is the average gap between vehicles and CV is how uneven the gaps are. With perfectly even spacing CV = 0, and the wait is H/2. So CV² is the share of *extra* waiting caused only by uneven spacing, with the same number of vehicles. This is a standard measure in transit planning, and it needs no schedule data.

**Limits** (stated on the page, in *Dig deeper*):
- Gaps are counted in stops, not minutes.
- Lines with branches (Red Line, some bus routes) number stops per branch, so their spacing score is overstated.
- Speed is estimated from GPS movement.
- Load is reported almost only by buses.

### How the real-time part works

A background thread ([dashboard/feed.py](../dashboard/feed.py)) brings in a new snapshot of about 300 vehicles every 4 s (every 2 s with the push stream) and hands it to the real-time engine ([dashboard/realtime.py](../dashboard/realtime.py)), which compares it with the previous snapshot. That one comparison produces:

- **Events** for the stream next to the map.
- **How long each vehicle has stood at its stop**, for the "held at a stop" measure.
- **Speed from GPS.** The MBTA feed sends no speed for buses or subway trains. The engine computes it as distance moved ÷ time between two reports of the same vehicle. On a late-night test it covered about 240 vehicles, with a median bus speed of about 13 km/h. Jumps over 120 km/h are ignored.
- **Trails**: each vehicle's path over the last 5 minutes.
- **Processing stats**: records processed, events per snapshot, and processing time. They are kept by the engine but not shown on the page.

### How fast the data arrives

Streaming is the point of the project, so the delay was cut down step by step:

| | Before | Now |
| --- | --- | --- |
| Who fetches data | The page, when someone viewed it | A background thread, always running |
| New data every | 10–15 s | **4 s** polling, or **as it happens** with the MBTA push stream |
| Screen redraw | 10–15 s | **2 s** |
| Processing per snapshot | — | 15–35 ms (measured) |

- **Without an API key** the feed polls every 4 s: 15 calls a minute, under the anonymous limit of 20. Measured: one snapshot every 4.0 s.
- **With `MBTA_API_KEY`** it opens the MBTA's server-sent-event stream, so the MBTA pushes each vehicle change as it happens. The stream requires a key; without one the MBTA returns HTTP 406. The stream code is tested with simulated events only, because no key was available.
- **The limit is the MBTA itself:** each vehicle reports its GPS only every 10–30 s, so even with zero processing delay the median position is about 15 s old.
- **The AWS path is slower:** in `dynamodb` mode the table only changes when M1's collector runs, once a minute. Making the AWS path truly streaming would mean M1 reading the MBTA push stream instead of polling every minute. That is a suggestion for the team.

The page takes about 0.25 s to draw on each refresh, or 0.4 s with every Dig deeper section open.

### Data sources

There are two data sources, selected with the `SOURCE` variable:

- `mbta` (default) reads the MBTA API directly. It needs no AWS, so it is the one to use for local development and as a fallback during a demo.
- `dynamodb` scans Member 2's `theclouders-mbta-m2-dev-latest` table in `ap-southeast-2`. This shows the real pipeline working end to end.

Both sources produce the same rows, so the page code does not change between them.

### What was cut to keep it to one page

An earlier version had five views (Business impact, Live ops, Data story, Live view, How the data gets here). They were merged into the one page above. The pipeline walkthrough (How the data gets here) moved to the project report. These parts were dropped because they repeated something else or were hard to explain in a demo: the 3D density toggle, the event-type filter, the fastest-vehicles table, the busiest-routes-by-events chart, the analyst summary (TL;DR) and its separate trend charts (the trend lines in the number tiles replace them), and the next-sprint plan (now in [Next steps](#next-steps)).

### Choices that follow the Member 2 handover

These come from [member3_handover.md](member3_handover.md):

- **Vehicle data is read from the `payload` map.** Member 2 stores the vehicle fields nested in `payload`, not as top-level attributes.
- **Numbers are converted from `Decimal` to `float`.** boto3 returns DynamoDB numbers as `Decimal`, and maps and charts need floats.
- **Old vehicles are hidden.** The `latest` table keeps a row for every vehicle ever seen, so the scan keeps only rows with `effective_updated_at` in the last 10 minutes (`FRESH_MINUTES`).
- **Vehicles are counted by `vehicle_id`.** It is the table key, so counts have no duplicates.
- **Vehicles without a route still appear.** They show on the map and in the counts, and are labelled "(no route)" in the chart.

## Monitoring

| Item | Watches | Fires when |
| --- | --- | --- |
Every name starts with the stack name, `theclouders-mbta-m3-monitoring`.

| Item | Watches | Fires when |
| --- | --- | --- |
| `…-collector-not-collecting` alarm | `TheCloudersMBTA/Collector` `CollectionSucceeded` on `theclouders-mbta-dev-collector` | No successful collection in 5 minutes (empty overnight pages still count as success) |
| `…-collector-errors` alarm | Lambda `Errors` on `theclouders-mbta-dev-collector` | Any collector error in 5 minutes |
| `…-processor-errors` alarm | Lambda `Errors` on `theclouders-mbta-m2-dev-consumer` | A whole processor batch failed in 5 minutes |
| `…-processor-record-failures` alarm | `TheCloudersMBTA/Processor` `RecordsFailed` | Any record failed in 5 minutes |
| `…-consumer-lag` alarm | Lambda `IteratorAge` (maximum) on the processor | The processor is more than 5 minutes behind |
| `…-dlq-not-empty` alarm | SQS `ApproximateNumberOfMessagesVisible` on `theclouders-mbta-m2-dev-dlq` | A record used up its retries |
| `…-pipeline` dashboard | Alarm status, collector runs, records at each stage, failures and DLQ, lag, DynamoDB writes, Scheduler | (charts only) |

Alarms notify the SNS topic `…-alerts`. Email is optional: give `AlertEmail` at deploy time and confirm the subscription. Deploy steps are in [monitoring/README.md](../monitoring/README.md).

## Changes from the first draft

The first draft of this work assumed a data contract before Member 1 and Member 2 had merged. It was rebuilt on top of their merged code:

| First draft assumed | Actual (merged in `main`) |
| --- | --- |
| Table `mbta-vehicles-latest`, Region `us-east-1` | `theclouders-mbta-m2-dev-latest`, `ap-southeast-2` |
| Flat fields such as `route_type` and `updated_at` | Fields nested in `payload`; freshness in `effective_updated_at`; no `route_type` |
| Stream `mbta-vehicles-stream`, Lambdas `mbta-collector` and `mbta-processor` | `theclouders-mbta-dev-vehicles`, `theclouders-mbta-dev-collector`, `theclouders-mbta-m2-dev-consumer` |

Because there is no `route_type`, the "route type" filter became a route filter. The draft's own `docs/data-contract.md` was dropped, because [record_schema.md](record_schema.md) and [member3_handover.md](member3_handover.md) are now the source of truth.

## How it was checked

- All unit tests pass: `python -m unittest discover -s tests`, 68 tests including 13 new dashboard tests. At the time, CI did not install pandas and skipped the 11 tests that need it; CI now installs the dashboard requirements.
- `cfn-lint` passes on `monitoring/monitoring.yaml`.
- CI's code checks (`ruff check` and `ruff format --check` on `tests/`) pass.
- The page was rendered with Streamlit's test runner against the live MBTA API, with every Dig deeper section open, with no errors. On a test at 04:18 Boston time it showed 68 vehicles on 26 routes, with the newest position 4 s old.

**Checked later, on 5 December 2026:** the monitoring stack was deployed and the dashboard ran with `SOURCE=dynamodb` against the real table. See the [deployment record](demo_runbook.md#deployment-record).

## Next steps

1. Check that an alert email arrives. One address was subscribed to the alerts topic and confirmed on 8 December 2026; no alarm has fired since, so no alert email has been seen yet.
2. Optional: host the dashboard online. The quickest way is Streamlit Community Cloud, which deploys `dashboard/app.py` from the GitHub repo. On AWS, use a small EC2 instance, or ECS behind an Application Load Balancer, with an IAM role that allows only `dynamodb:Scan` on the `latest` table. Avoid App Runner: community reports say it does not support WebSockets, which Streamlit needs.
3. Optional: use the `history` table for time-of-day trends, such as rush hour against overnight, and the real gap in minutes between vehicles on each route.
4. Optional: publish bunching and silent vehicles as CloudWatch custom metrics with alarms, so the team is alerted without opening the dashboard.
