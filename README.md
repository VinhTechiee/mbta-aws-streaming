# MBTA AWS Streaming

Real-Time Public Transportation Data Streaming and Cloud Monitoring on AWS · CO3141 · The Clouders

Member 1 polls MBTA V3 vehicle data every minute when the schedule is enabled. The Python 3.12 Lambda archives each response page in S3 and publishes normalized vehicle records to Kinesis Data Streams. Member 2 consumes the stream and writes to DynamoDB.

- [Vehicle record contract and synthetic fixtures](docs/record_schema.md)
- [Member 2 handover and integration checks](docs/member2_handover.md)
- [Live MBTA measurements and local keyed capture](docs/mbta_live_capture.md)
- [Collector configuration, failure handling, and replay runbook](docs/runbook.md)
- [Sydney deployment readiness, SAM procedure, and cost estimate](docs/deployment.md)
- [Member 3 dashboard and monitoring: what was built and how to run it](docs/member3_dashboard.md)
- [Member 3 handover to the team: deploying the whole pipeline to AWS, step by step](docs/member3_to_all_handover.md)
- [Demo runbook: deploy, verify end to end, present, and stop (PowerShell)](docs/demo_runbook.md)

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

**Real-Time Public Transportation Data Streaming and Cloud Monitoring on AWS**

A Cloud Computing mini-project that collects live MBTA vehicle data, processes and stores streaming records on AWS, and presents results through a dashboard with cloud monitoring.

## Data Source

- [MBTA V3 API — Vehicles](https://api-v3.mbta.com/docs/swagger/index.html#/Vehicle/ApiWeb_VehicleController_index)

## Team & Responsibilities

| Member | Responsibility | Branch |
| --- | --- | --- |
| Le Hien Vinh | Data Collection & Streaming; System Architecture | `m1-collector` |
| Huy Ton | Stream Processing & Storage | `m2-processor` |
| Dang Thanh Phu | Dashboard & Cloud Monitoring | `m3-dashboard` |

## Workflow

`MBTA API → Data Collection → Streaming → Processing & Storage → Dashboard & Monitoring`

```text
EventBridge Scheduler (1 min) → Collector Lambda → S3 raw archive
                                       └→ Kinesis (1 shard) → Processor Lambda → DynamoDB history + latest → Streamlit dashboard
                                                                     └→ SQS DLQ (failed records)
CloudWatch: custom collector and processor metrics, Lambda, Kinesis, SQS and DynamoDB metrics → 6 alarms → SNS (optional email)
```

Everything runs in Sydney (`ap-southeast-2`) in four stacks: `theclouders-mbta-artifacts`, `theclouders-mbta-dev` (M1), `theclouders-mbta-m2-dev` (M2), and `theclouders-mbta-m3-monitoring` (M3).

## Collaboration

- Develop on your assigned branch.
- Open a Pull Request for review before merging into `main`.
- Never commit AWS credentials, API keys, or `.env` files.

## Status

**Integrated and deployable.** All three members' parts are implemented, tested together, and deployed by the procedure in the [demo runbook](docs/demo_runbook.md), which also records what was verified in AWS.
