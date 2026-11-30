# MBTA AWS Streaming

Real-Time Public Transportation Data Streaming and Cloud Monitoring on AWS · CO3141 · The Clouders

Member 1 polls MBTA V3 vehicle data every minute when the schedule is enabled. The Python 3.12 Lambda archives each response page in S3 and publishes normalized vehicle records to Kinesis Data Streams. Member 2 consumes the stream and writes to DynamoDB.

- [Vehicle record contract and synthetic fixtures](docs/record_schema.md)
- [Member 2 handover and integration checks](docs/member2_handover.md)
- [Live MBTA measurements and local keyed capture](docs/mbta_live_capture.md)
- [Collector configuration, failure handling, and replay runbook](docs/runbook.md)
- [Sydney deployment readiness, SAM procedure, and cost estimate](docs/deployment.md)

## Local verification

Run from the repository root with Python 3.12. The same checks run on GitHub pull requests and pushes to `m1-collector`.

```sh
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
python -m ruff check --select E4,E7,E9,F,I --target-version py312 producer tests scripts capture_vehicle.py
python -m ruff format --check --target-version py312 producer tests scripts capture_vehicle.py
python scripts/render_console_template.py template.console.json
cfn-lint --template template.yaml template.console.json
```

Tests use checked-in synthetic fixtures, mocked AWS clients, and in-memory HTTP responses. `template.yaml` is the SAM source. The console template is generated locally from it, with the Lambda ZIP location supplied as parameters.
