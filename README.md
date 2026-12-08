# MBTA AWS Streaming

Real-Time Public Transportation Data Streaming and Cloud Monitoring on AWS · CO3141 · The Clouders

A Cloud Computing mini-project that collects live MBTA vehicle data, processes and stores it as a stream on AWS, and presents it in a dashboard with cloud monitoring. Data source: [MBTA V3 API, vehicles](https://api-v3.mbta.com/docs/swagger/index.html#/Vehicle/ApiWeb_VehicleController_index).

## Architecture

```text
EventBridge Scheduler (1 min) → Collector Lambda ─┬→ S3 raw archive (each page as raw JSON)
                                                  └→ Kinesis (1 shard) → Processor Lambda → DynamoDB history + latest → Streamlit dashboard
                                                                             └→ SQS DLQ (positions of failed records)
CloudWatch: custom collector and processor metrics, Lambda, Kinesis, SQS and DynamoDB metrics → 6 alarms → SNS (optional email)
```

1. While its schedule is enabled, EventBridge Scheduler starts the collector every minute. The collector reads the vehicle pages for the configured routes (Red, Orange, and bus 1 by default).
2. From each page the collector produces two outputs: the raw JSON, archived in S3, and one normalized record per vehicle, published to Kinesis. The records go straight from the collector to the stream, and the processor never reads S3. The two writes are ordered, though: the collector publishes a page only after S3 has confirmed its archive, so a failed archive write ends the poll before that page is published.
3. A Lambda event source mapping reads the stream and invokes the processor in batches. The processor validates each record, adds it to the `history` table, and updates the `latest` table if the observation is newer.
4. With `SOURCE=dynamodb`, the Streamlit dashboard reads the `latest` table. By default it reads the MBTA API directly instead. It runs outside AWS, for example on a laptop.
5. CloudWatch alarms watch the collector, the processor, the processing lag, and the dead-letter queue, and notify an SNS topic.

The AWS resources are in Sydney (`ap-southeast-2`), in four stacks: `theclouders-mbta-artifacts` (code packages), `theclouders-mbta-dev` (collector), `theclouders-mbta-m2-dev` (processor), and `theclouders-mbta-m3-monitoring` (monitoring).

### Design choices

| Choice | Reason |
| --- | --- |
| Archive the raw page in S3 as a second output, apart from the stream | The original response can be examined or replayed into DynamoDB for 30 days. Publishing waits for the archive, so every published record has had its source page stored |
| Kinesis between the collector and the processor | The collector can keep publishing while the processor is failing, and records stay in the stream for 24 hours. One shard is far above the observed load of about 40 records a minute for the default routes |
| One poll a minute, reserved concurrency of 1, and no configured retries | At most one poll runs at a time, and an undelivered poll expires after 60 seconds |
| Conditional writes, with history keyed by vehicle and capture time | Redelivered records add no history rows, and older data cannot replace newer data in `latest` |
| Separate `history` and `latest` tables | The dashboard reads the current state without reading the time series. History items are set to expire after 7 days |
| Partial batch responses, batch bisection, two retries, and a dead-letter queue | A record that keeps failing has its position in the stream sent to the queue, and processing moves on |
| Lambda and on-demand DynamoDB | No servers to manage. The Kinesis shard is the main fixed cost |

## Run the dashboard

With Python 3.12, from the repository root:

```sh
python -m pip install -r dashboard/requirements.txt
streamlit run dashboard/app.py
```

This reads the MBTA API directly and needs no AWS account. To show the data that went through the pipeline, see [reading from AWS](dashboard/README.md#read-from-the-aws-pipeline).

## Local verification

Run from the repository root with Python 3.12. The same checks run on GitHub pull requests and pushes to `m1-collector`.

```sh
python -m pip install -r requirements-dev.txt -r dashboard/requirements.txt
python -m unittest discover -s tests -v
python -m ruff check --select E4,E7,E9,F,I --target-version py312 producer processor tests scripts capture_vehicle.py
python -m ruff format --check --target-version py312 producer processor tests scripts capture_vehicle.py
python scripts/render_console_template.py template.console.json
cfn-lint --template template.yaml template.console.json infra/m2_processor.yaml infra/bootstrap.yaml monitoring/monitoring.yaml
```

Without the dashboard requirements, the tests that need pandas are reported as skipped. Tests use checked-in synthetic fixtures, mocked AWS clients, and in-memory HTTP responses. `template.yaml` is the SAM source. The console template is generated locally from it, with the Lambda ZIP location supplied as parameters.

## Deploy, operate, and stop

AWS SAM deploys the collector, and CloudFormation deploys the artifact, processor, and monitoring stacks. Each deployment goes through a reviewed change set after the account guard passes, and the collector's schedule is disabled by default. Follow the [demo runbook](docs/demo_runbook.md); the [deployment rules](docs/deployment.md#rules-for-every-deployment) apply to every step. To stop the costs, follow the [cost cleanup plan](docs/cost_cleanup_plan.md).

## Documentation

- [Vehicle record contract and synthetic fixtures](docs/record_schema.md)
- [Collector configuration, failure handling, and replay runbook](docs/runbook.md)
- [Processor: modules, packaging, and replay rules](processor/README.md)
- [Dashboard: modes, settings, and files](dashboard/README.md)
- [Monitoring: alarms, deployment, and reading the counts](monitoring/README.md)
- [Dashboard and monitoring design notes](docs/member3_dashboard.md)
- [Sydney deployment rules, SAM procedure, and cost estimate](docs/deployment.md)
- [Demo runbook: deploy, verify end to end, present, and stop (PowerShell)](docs/demo_runbook.md)
- [Cost cleanup plan](docs/cost_cleanup_plan.md)
- [Collector to processor handover](docs/member2_handover.md)
- [Processor to dashboard handover: tables and queries](docs/member3_handover.md)
- [Whole-pipeline deployment handover](docs/member3_to_all_handover.md)
- [Live MBTA measurements and local keyed capture](docs/mbta_live_capture.md)

## Team and responsibilities

| Member | Responsibility | Branch |
| --- | --- | --- |
| Le Hien Vinh | Data Collection & Streaming; System Architecture | `m1-collector` |
| Huy Ton | Stream Processing & Storage | `m2-processor` |
| Dang Thanh Phu | Dashboard & Cloud Monitoring | `m3-dashboard` |

## Collaboration

- Develop on your assigned branch.
- Open a Pull Request for review before merging into `main`.
- Never commit AWS credentials, API keys, or `.env` files.

## Status

**Integrated and deployable.** All three parts are implemented, tested together, and deployed by the procedure in the [demo runbook](docs/demo_runbook.md), which also records what was verified at the first deployment.
