# Member 2 — Stream Processor (`processor/`)

Consumes normalized MBTA vehicle records from the Member 1 Kinesis Data Stream, validates and converts numeric types for DynamoDB, persists snapshot history and latest vehicle state idempotently, and supports replay from the Member 1 S3 raw archive.

For the DynamoDB table schemas and query patterns handed over to Member 3, see [docs/member3_handover.md](../docs/member3_handover.md).

## Module Layout

- [handler.py](handler.py) — Lambda entry point (`processor.handler.lambda_handler`), structured JSON logging, CloudWatch metrics in namespace `TheCloudersMBTA/Processor` (`RecordsReceived`, `HistoryInserted`, `LatestUpdated`, `RecordsInvalid`, `RecordsFailed`), and `ReportBatchItemFailures` response. An invalid record is reported as a failed item; the event source mapping retries it twice, then sends its shard and sequence details to the DLQ and moves on.
- [validator.py](validator.py) — Strict Base64/UTF-8/JSON decoding, envelope validation, UTC normalization, and `Decimal` conversion.
- [dynamo_writer.py](dynamo_writer.py) — Idempotent conditional writes to `history` and freshness-guarded upserts to `latest`. History items carry `expires_at` (epoch seconds, `HISTORY_TTL_DAYS` after `collected_at`, default 7), which DynamoDB TTL uses to delete them.
- [reprocess_raw.py](reprocess_raw.py) — CLI to replay archived raw JSON:API pages from Member 1's S3 bucket into DynamoDB. An unreadable object is counted in `files_failed` and skipped.

## Local Verification & Packaging

```powershell
python -m unittest discover -s tests -v
python -m ruff check --select E4,E7,E9,F,I --target-version py312 processor tests/test_processor.py
python -m ruff format --check --target-version py312 processor tests/test_processor.py
cfn-lint --template infra/m2_processor.yaml
```

Package the Lambda with the packaging script. It writes only the four modules the Lambda imports, under a `processor/` folder, with fixed timestamps, so the same code always gives the same bytes. It prints the zip's SHA-256 and an S3 key named after it, so CloudFormation updates the function exactly when the code changes:

```powershell
$Package = python scripts/package_processor.py --output processor.zip | ConvertFrom-Json
$Package.key   # mbta/processor/dev/processor-<first 16 hex of the hash>.zip
```

## Deployment & Raw Replay

Deploy [infra/m2_processor.yaml](../infra/m2_processor.yaml) after Member 1 provides the collector `StreamArn`:

```powershell
aws s3 cp processor.zip "s3://<ARTIFACT_BUCKET>/$($Package.key)" --profile mbta-aws --region ap-southeast-2
aws cloudformation deploy `
  --template-file infra/m2_processor.yaml `
  --stack-name theclouders-mbta-m2-dev `
  --profile mbta-aws --region ap-southeast-2 `
  --capabilities CAPABILITY_NAMED_IAM --no-execute-changeset `
  --tags Project=TheCloudersMBTA Environment=dev `
  --parameter-overrides `
    StreamArn=<M1_STREAM_ARN> `
    ProcessorCodeBucket=<ARTIFACT_BUCKET> `
    "ProcessorCodeKey=$($Package.key)"
```

Run the deployment guard first, review the change set, then execute it. See the [demo runbook](../docs/demo_runbook.md).

Replay archived raw pages from S3. Replay is idempotent, so pages already processed count as `history_duplicates`:

```powershell
$env:AWS_PROFILE = 'mbta-aws'
python -m processor.reprocess_raw `
  --bucket <M1_RAW_BUCKET> `
  --prefix raw/vehicle/ `
  --history-table theclouders-mbta-m2-dev-history `
  --latest-table theclouders-mbta-m2-dev-latest
```
