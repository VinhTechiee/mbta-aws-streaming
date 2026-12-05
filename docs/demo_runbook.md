# Demo runbook: deploy, verify, present, and stop

This runbook deploys the whole MBTA pipeline to AWS, proves each stage works with real data, and stops it after the demo. Run it in PowerShell from the repository root. It uses only the `mbta-aws` profile in Sydney (`ap-southeast-2`).

```text
EventBridge Scheduler (1 min) → Collector Lambda → S3 raw archive
                                       └→ Kinesis (1 shard) → Processor Lambda → DynamoDB history + latest → Streamlit dashboard
                                                                     └→ SQS DLQ (failed records)
CloudWatch metrics → 6 alarms → SNS topic (optional email)
```

| Stack | Template | Owner |
| --- | --- | --- |
| `theclouders-mbta-artifacts` | [infra/bootstrap.yaml](../infra/bootstrap.yaml) | Member 1 |
| `theclouders-mbta-dev` | [template.yaml](../template.yaml) (SAM) | Member 1 |
| `theclouders-mbta-m2-dev` | [infra/m2_processor.yaml](../infra/m2_processor.yaml) | Member 2 |
| `theclouders-mbta-m3-monitoring` | [monitoring/monitoring.yaml](../monitoring/monitoring.yaml) | Member 3 |

> **Shared account.** The AWS account is shared with ThinkAlpha. Create, change, or delete only `theclouders-mbta-*` resources. Never touch other resources, even to fix a name conflict. If a command reports that a name already exists, stop and ask the account owner.

## 0. Before you start

You need AWS CLI v2, SAM CLI, and Python 3.12 with `requirements-dev.txt` installed. The local checks must pass:

```powershell
python -m unittest discover -s tests
python -m ruff check --select E4,E7,E9,F,I --target-version py312 producer processor tests scripts capture_vehicle.py
python scripts/render_console_template.py template.console.json
cfn-lint --template template.yaml template.console.json infra/m2_processor.yaml infra/bootstrap.yaml monitoring/monitoring.yaml
```

Sign in and set the shared variables. The account ID is read from STS and never written to a file in the repository, because the repository is public.

```powershell
aws login --profile mbta-aws                       # only if the session has expired
$MbtaAws     = @('--profile', 'mbta-aws', '--region', 'ap-southeast-2')
$MbtaTags    = @('Project=TheCloudersMBTA', 'Environment=dev')
$MbtaAccount = aws sts get-caller-identity @MbtaAws --query Account --output text
$Artifacts   = "theclouders-mbta-artifacts-$MbtaAccount-ap-southeast-2"
$RawBucket   = "theclouders-mbta-dev-$MbtaAccount-ap-southeast-2-raw"

function Confirm-MbtaAccount {
    python scripts/verify_deployment_account.py --expected-account $MbtaAccount --check-build
    if ($LASTEXITCODE -ne 0) { throw 'Deployment guard failed. Stop.' }
}

# Show the change set CloudFormation prepared for a stack, then run it only after you type yes.
function Invoke-ReviewedChangeSet([string]$Stack, [string]$Wait) {
    $ChangeSet = aws cloudformation list-change-sets --stack-name $Stack @MbtaAws `
        --query "Summaries[?ExecutionStatus=='AVAILABLE'] | [-1].ChangeSetId" --output text
    aws cloudformation describe-change-set --change-set-name $ChangeSet @MbtaAws `
        --query 'Changes[].ResourceChange.[Action,LogicalResourceId,ResourceType,Replacement]' --output table
    if ((Read-Host "Execute this change set on $Stack? Type yes") -ne 'yes') { throw 'Not executed.' }
    aws cloudformation execute-change-set --change-set-name $ChangeSet @MbtaAws
    aws cloudformation wait $Wait --stack-name $Stack @MbtaAws
    if ($LASTEXITCODE -ne 0) { throw "$Stack did not reach the expected state." }
}
```

`Confirm-MbtaAccount` must print *Verified the approved MBTA account*. If it prints *Deployment blocked*, stop.

## 1. Artifact bucket

```powershell
Confirm-MbtaAccount
aws cloudformation deploy @MbtaAws --stack-name theclouders-mbta-artifacts `
  --template-file infra/bootstrap.yaml --tags @MbtaTags --no-execute-changeset
Invoke-ReviewedChangeSet theclouders-mbta-artifacts stack-create-complete
```

Expect two `Add` rows: `ArtifactBucket` and `ArtifactBucketPolicy`.

## 2. Collector, with the schedule off

```powershell
sam build --template-file template.yaml --no-cached
Confirm-MbtaAccount
sam deploy --template-file .aws-sam/build/template.yaml @MbtaAws `
  --stack-name theclouders-mbta-dev --s3-bucket $Artifacts --s3-prefix mbta/collector/dev `
  --capabilities CAPABILITY_NAMED_IAM --tags @MbtaTags `
  --parameter-overrides "TheCloudersAccountId=$MbtaAccount" ScheduleState=DISABLED `
  --no-execute-changeset
Invoke-ReviewedChangeSet theclouders-mbta-dev stack-create-complete
$StreamArn = aws cloudformation describe-stacks --stack-name theclouders-mbta-dev @MbtaAws `
  --query "Stacks[0].Outputs[?OutputKey=='StreamArn'].OutputValue" --output text
```

Expect only `Add` rows, all named `theclouders-mbta-dev-*`. `ApiKeyParameter` is left empty, so the collector uses MBTA's anonymous quota (20 requests per minute) and its role gets no Parameter Store access. To use a key later, see [deployment rule 4](deployment.md#rules-for-every-deployment).

## 3. Processor

```powershell
$Package = python scripts/package_processor.py --output processor.zip | ConvertFrom-Json
Confirm-MbtaAccount
aws s3 cp processor.zip "s3://$Artifacts/$($Package.key)" @MbtaAws
aws cloudformation deploy @MbtaAws --stack-name theclouders-mbta-m2-dev `
  --template-file infra/m2_processor.yaml --capabilities CAPABILITY_NAMED_IAM --tags @MbtaTags `
  --parameter-overrides "StreamArn=$StreamArn" "ProcessorCodeBucket=$Artifacts" "ProcessorCodeKey=$($Package.key)" `
  --no-execute-changeset
Invoke-ReviewedChangeSet theclouders-mbta-m2-dev stack-create-complete
Remove-Item processor.zip
```

## 4. Monitoring

```powershell
Confirm-MbtaAccount
aws cloudformation deploy @MbtaAws --stack-name theclouders-mbta-m3-monitoring `
  --template-file monitoring/monitoring.yaml --tags @MbtaTags --no-execute-changeset
Invoke-ReviewedChangeSet theclouders-mbta-m3-monitoring stack-create-complete
```

For email alerts, add `--parameter-overrides AlertEmail=<address>` with the owner's consent. AWS sends a confirmation email; alerts arrive only after the owner clicks **Confirm subscription**.

The `…-collector-not-collecting` alarm goes to ALARM within 5 minutes, because the schedule is still off. That is expected.

## 5. End-to-end check with one manual run

Run the collector once and follow the data through each stage:

```powershell
aws lambda invoke --function-name theclouders-mbta-dev-collector @MbtaAws --cli-read-timeout 70 collector-out.json
Get-Content collector-out.json        # {"published": <records>, "pages": 1}
```

| Stage | Command | Expect |
| --- | --- | --- |
| A. Collector log | `aws logs filter-log-events --log-group-name /aws/lambda/theclouders-mbta-dev-collector --filter-pattern collection_complete --max-items 1 @MbtaAws --query 'events[0].message'` | `collection_complete` with the same record count |
| B. S3 archive | `aws s3api list-objects-v2 --bucket $RawBucket --prefix raw/vehicle/ @MbtaAws --query 'reverse(sort_by(Contents,&LastModified))[0].[Key,Size]'` | A new `raw/vehicle/YYYY/MM/DD/HH/…json` object |
| C. Kinesis | CloudWatch `AWS/Kinesis` `IncomingRecords` for `theclouders-mbta-dev-vehicles`, or the dashboard's *Records* chart | Equals `published` |
| D. Processor log | `aws logs filter-log-events --log-group-name /aws/lambda/theclouders-mbta-m2-dev-consumer --filter-pattern batch_complete @MbtaAws --query 'events[].message'` | `history_inserted` adds up to `published`, `failed` is 0 |
| E. DynamoDB | `aws dynamodb scan --table-name theclouders-mbta-m2-dev-latest --select COUNT @MbtaAws` (and `-history`) | Counts above 0 |
| F. Dashboard | See [section 7](#7-present-the-dashboard) | Caption names the DynamoDB table; vehicles on the map |
| G. Monitoring | `aws cloudwatch describe-alarms --alarm-name-prefix theclouders-mbta-m3-monitoring @MbtaAws --query 'MetricAlarms[].[AlarmName,StateValue]' --output table` | All OK except `collector-not-collecting` until the schedule runs |

Between about 01:00 and 05:00 Boston time (13:00 to 17:00 in Vietnam), MBTA runs no trains, so `published` can be 0. The run still counts as a success (`EmptyCollection=1`).

## 6. Turn the schedule on

Only after stages A to E pass:

```powershell
Confirm-MbtaAccount
sam deploy --template-file .aws-sam/build/template.yaml @MbtaAws `
  --stack-name theclouders-mbta-dev --s3-bucket $Artifacts --s3-prefix mbta/collector/dev `
  --capabilities CAPABILITY_NAMED_IAM --tags @MbtaTags `
  --parameter-overrides "TheCloudersAccountId=$MbtaAccount" ScheduleState=ENABLED `
  --no-execute-changeset
Invoke-ReviewedChangeSet theclouders-mbta-dev stack-update-complete
```

The change set must show one `Modify` row, for `Schedule`, with no replacement. Within 5 minutes, `…-collector-not-collecting` returns to OK.

## 7. Present the dashboard

```powershell
python -m pip install -r dashboard/requirements.txt
$env:SOURCE = 'dynamodb'
$env:AWS_PROFILE = 'mbta-aws'
streamlit run dashboard/app.py
```

Open http://localhost:8501. The caption must say *Source: DynamoDB `theclouders-mbta-m2-dev-latest` (ap-southeast-2)*. Only this mode proves the AWS pipeline; direct MBTA mode shows a warning banner and is for comparison only (`$env:ROUTE_IDS = 'Red,Orange,1'`, `Remove-Item Env:SOURCE`).

Suggested demo order:

1. Architecture diagram above, and the four stacks in the CloudFormation console.
2. The CloudWatch dashboard `theclouders-mbta-m3-monitoring-pipeline`: collector runs every minute, and the same record counts at each stage.
3. An S3 raw object, and a `latest` item in the DynamoDB console.
4. The Streamlit dashboard in DynamoDB mode.
5. The failure path: a bad record goes to the DLQ and raises alarms (next section, or the recorded result below).

### What each member explains

| Member | Part | Key points |
| --- | --- | --- |
| Member 1 | Collector (`producer/`, `template.yaml`) | Scheduler calls the Lambda once a minute. Each MBTA page is saved to S3 *before* its records go to Kinesis, so any page can be replayed. Records are partitioned by route. Retries are bounded so one bad minute cannot pile up. An empty overnight page is a success, not an error. |
| Member 2 | Processor (`processor/`, `infra/m2_processor.yaml`) | Kinesis triggers the Lambda in batches. Writes are idempotent: `history` accepts each `(vehicle_id, collected_at)` once, and `latest` only moves forward in time, so duplicates and replays are harmless. A bad record is retried twice, then recorded in the DLQ and skipped, so it never blocks the stream. History expires after 7 days. |
| Member 3 | Monitoring and dashboard (`monitoring/`, `dashboard/`) | Custom metrics count records at every stage, so the CloudWatch dashboard shows the same numbers flowing through. Six alarms cover "stopped collecting", errors, failed records, lag, and the DLQ. The Streamlit app reads the `latest` table, so what it shows went through the whole pipeline. |
| Everyone | Isolation and safety | The AWS account is shared, so every name starts with the stack name, roles sit under `/theclouders/mbta/`, and a guard script checks the account before every deployment. Every deployment was a reviewed change set. |

## 8. Controlled failure test (optional)

This proves that a bad record is retried, skipped, recorded in the DLQ, and alarmed, without touching real data. It sends one record that is not JSON, labelled as a test:

```powershell
$Bad = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('CONTROLLED-FAILURE-TEST: not JSON'))
aws kinesis put-record --stream-name theclouders-mbta-dev-vehicles --partition-key controlled-failure-test --data $Bad @MbtaAws
```

Note the returned `SequenceNumber`. Within a few minutes:

- the processor log shows `record_validation_failed` for that sequence three times (first try and two retries);
- `theclouders-mbta-m2-dev-dlq` holds one message whose `KinesisBatchInfo` covers that sequence;
- `…-processor-record-failures` and, after SQS reports its metric, `…-dlq-not-empty` go to ALARM.

Afterwards, remove only that test message:

```powershell
$Dlq = aws sqs get-queue-url --queue-name theclouders-mbta-m2-dev-dlq @MbtaAws --query QueueUrl --output text
aws sqs receive-message --queue-url $Dlq --max-number-of-messages 1 --visibility-timeout 60 @MbtaAws
# Check the body names the test sequence number, then:
aws sqs delete-message --queue-url $Dlq --receipt-handle '<ReceiptHandle from the message above>' @MbtaAws
```

The alarms return to OK on their own after 5 to 10 minutes.

## 9. Stop after the demo

**Pause (keeps data, about US$0.44 a day for the Kinesis shard):** run section 6 with `ScheduleState=DISABLED`.

**Remove the running cost:** delete the stacks in reverse order. Run each line only after the previous one finished.

```powershell
aws cloudformation delete-stack --stack-name theclouders-mbta-m3-monitoring @MbtaAws
aws cloudformation wait stack-delete-complete --stack-name theclouders-mbta-m3-monitoring @MbtaAws
aws cloudformation delete-stack --stack-name theclouders-mbta-m2-dev @MbtaAws
aws cloudformation wait stack-delete-complete --stack-name theclouders-mbta-m2-dev @MbtaAws
aws cloudformation delete-stack --stack-name theclouders-mbta-dev @MbtaAws
aws cloudformation wait stack-delete-complete --stack-name theclouders-mbta-dev @MbtaAws
```

The two DynamoDB tables, the raw bucket, and the artifact bucket are retained on purpose. Delete them by hand, with the owner's approval, only when nobody needs the data.

## Deployment record

First deployment, 5 December 2026 (UTC), from commit `806a328` on `m1-demo-deployment`, by the `mbta-aws` profile in `ap-southeast-2`. The deployment guard passed before every stack. Every change set was reviewed before execution and contained only the expected rows.

| Stack | Change set | Result |
| --- | --- | --- |
| `theclouders-mbta-artifacts` | 2 × Add | `CREATE_COMPLETE`. Bucket private (all four public-access blocks on), SSE-S3, TLS-only policy |
| `theclouders-mbta-dev` | 10 × Add, `ScheduleState=DISABLED`, `ApiKeyParameter=/theclouders/mbta/api-key` | `CREATE_COMPLETE`. Schedule confirmed `DISABLED` |
| `theclouders-mbta-m2-dev` | 7 × Add, real `StreamArn`, key `mbta/processor/dev/processor-9719926f9e87f579.zip` | `CREATE_COMPLETE`. TTL `ENABLED` on `expires_at`; mapping enabled with 2 retries, bisect, `ReportBatchItemFailures`, DLQ destination |
| `theclouders-mbta-m3-monitoring` | 8 × Add, no `AlertEmail` | `CREATE_COMPLETE`. Six alarms moved from `INSUFFICIENT_DATA` to `OK` |
| `theclouders-mbta-dev` (update) | 1 × Modify `Schedule`, no replacement | `UPDATE_COMPLETE` at 02:28 UTC. Schedule `ENABLED`, `rate(1 minute)` |

The API key SecureString `/theclouders/mbta/api-key` already existed (Standard, `aws/ssm`, created 30 November 2026). Its value was never read outside the collector. MBTA accepted it: the collector logged a remaining quota of 999 out of 1,000 per minute.

### End-to-end result of the manual run (02:24:50 UTC, 21:24 in Boston)

| Stage | Observed |
| --- | --- |
| A. Collector | `{"pages": 1, "published": 37}`, no function error, 4.6 s. Log: `api_success` → `raw_saved` → `page_complete` → `collection_complete` (`published` 37, `empty` false) and the metric line |
| B. S3 | `raw/vehicle/2026/12/05/02/vehicle_022450_<request-id>_000.json`, 74,036 bytes, SSE-S3, versioned, metadata `collected-at` = `2026-12-05T02:24:50.837Z` |
| C. Kinesis | `IncomingRecords` = 37 |
| D. Processor | One batch: `total` 37, `history_inserted` 37, `latest_updated` 37, `invalid` 0, `failed` 0 |
| E. DynamoDB | `history` 37 items, `latest` 37 items (19 Red, 13 Orange, 5 on bus route 1). `expires_at` exactly 7 days after `collected_at` |
| F. Dashboard | Streamlit app run headless with `SOURCE=dynamodb`: caption *Source: DynamoDB `theclouders-mbta-m2-dev-latest` (ap-southeast-2)*, 37 vehicles, 3 routes, no errors or warnings |
| G. Monitoring | Custom metrics in CloudWatch: `CollectionSucceeded` 1, `RecordsPublished` 37, `HistoryInserted` 37, `RecordsFailed` 0 |

Each stage reported the same 37 records.

### Controlled failure test (02:26:13 UTC)

One labelled non-JSON record was put on the stream with partition key `controlled-failure-test`. The processor rejected it three times within one second (`record_validation_failed`, *Invalid Base64, UTF-8, or JSON payload*), each time for exactly that sequence number. The event source mapping then sent one message to `theclouders-mbta-m2-dev-dlq`: condition `RetryAttemptsExhausted`, `approximateInvokeCount` 3, batch size 1, start and end sequence equal to the test record. No real record was affected.

`…-processor-record-failures` went to ALARM at 02:27:24 UTC and `…-dlq-not-empty` at 02:28:45 UTC. Both alarm histories show *Successfully executed action* on the `…-alerts` SNS topic. No email subscription exists, so email delivery itself was not tested. The test message, identified by its sequence number, was then deleted from the DLQ, leaving the queue empty. Both alarms cleared on their own (02:32 and 02:35 UTC), and all six alarms were `OK` at 02:36 UTC.

### Scheduled operation

The schedule was enabled at 02:28 UTC. Its first nine runs (02:28 to 02:36 UTC) all completed, with 0 failures or timeouts:

| Measure | Value |
| --- | --- |
| Collector runs, records published | 9 runs, 336 records (37 or 38 per run) |
| Kinesis `IncomingRecords` | 336 |
| Processor batches | 9: 336 received, 336 inserted into `history`, 336 `latest` updates, 0 invalid, 0 failed, 0 duplicates |
| Tables | `history` 373 (37 from the manual run + 336), `latest` 38 vehicles |
| Scheduler | `AWS/Scheduler` `InvocationAttemptCount` reported for schedule group `theclouders-mbta-dev-vehicles` |
