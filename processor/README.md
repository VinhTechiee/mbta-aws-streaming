# Member 2 — Stream Processor (`processor/`)

Consumes normalized MBTA vehicle records from the Member 1 Kinesis Data Stream, validates and converts numeric types for DynamoDB, persists snapshot history and latest vehicle state idempotently, and supports replay from the Member 1 S3 raw archive.

For the DynamoDB table schemas and query patterns handed over to Member 3, see [docs/member3_handover.md](../docs/member3_handover.md).

## Module Layout

- [handler.py](handler.py) — Lambda entry point (`processor.handler.lambda_handler`), structured JSON logging, and `ReportBatchItemFailures` response.
- [validator.py](validator.py) — Strict Base64/UTF-8/JSON decoding, envelope validation, UTC normalization, and `Decimal` conversion.
- [dynamo_writer.py](dynamo_writer.py) — Idempotent conditional writes to `history` and freshness-guarded upserts to `latest`.
- [reprocess_raw.py](reprocess_raw.py) — CLI to replay archived raw JSON:API pages from Member 1's S3 bucket into DynamoDB.

## Local Verification & Packaging

```powershell
python -m unittest discover -s tests -v
python -m ruff check --select E4,E7,E9,F,I --target-version py312 processor tests/test_processor.py
python -m ruff format --check --target-version py312 processor tests/test_processor.py
python -m cfnlint --template infra/m2_processor.yaml
```

Package `processor/` (preserving the `processor/` root folder for `processor.handler.lambda_handler`):

```powershell
Compress-Archive -Path processor -DestinationPath processor.zip -Force
```

## Deployment & Raw Replay

Deploy [infra/m2_processor.yaml](../infra/m2_processor.yaml) after Member 1 provides the collector `StreamArn`:

```powershell
aws cloudformation deploy `
  --template-file infra/m2_processor.yaml `
  --stack-name theclouders-mbta-m2-dev `
  --region ap-southeast-2 `
  --capabilities CAPABILITY_NAMED_IAM `
  --tags Project=TheClouders Workload=MBTA `
  --parameter-overrides `
    StreamArn=<M1_STREAM_ARN> `
    ProcessorCodeBucket=<ARTIFACT_BUCKET> `
    ProcessorCodeKey=mbta/processor/dev/processor.zip
```

Replay archived raw pages from S3:

```powershell
python -m processor.reprocess_raw `
  --bucket <M1_RAW_BUCKET> `
  --prefix raw/vehicle/ `
  --history-table theclouders-mbta-m2-dev-history `
  --latest-table theclouders-mbta-m2-dev-latest
```
