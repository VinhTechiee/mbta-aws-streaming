# Demo runbook: deploy, verify, present, and stop

This runbook covers the MBTA pipeline as it is deployed in AWS: how to check it, present it, start and stop it, add email alerts, and remove it. It also records what was observed during the first deployment. Run every command in PowerShell from the repository root. Use only the `mbta-aws` profile, in Sydney (`ap-southeast-2`).

## Architecture

```text
EventBridge Scheduler (every minute)
  └→ Collector Lambda ──→ S3 raw archive (each MBTA page, before streaming)
        └→ Kinesis stream (1 shard) ──→ Processor Lambda ──→ DynamoDB history (7-day TTL) + latest
                                              └→ SQS DLQ (records that failed 3 times)
                                                                  └→ Streamlit dashboard (SOURCE=dynamodb)
CloudWatch: collector and processor metrics + Lambda, Kinesis, SQS, DynamoDB metrics
  └→ 6 alarms ──→ SNS topic (email only after an owner subscribes and confirms)
```

## Deployed stacks

| Stack | Template | Owner | Status on 5 December 2026 |
| --- | --- | --- | --- |
| `theclouders-mbta-artifacts` | [infra/bootstrap.yaml](../infra/bootstrap.yaml) | Member 1 | `CREATE_COMPLETE` |
| `theclouders-mbta-dev` | [template.yaml](../template.yaml) (SAM) | Member 1 | `UPDATE_COMPLETE` (schedule enabled) |
| `theclouders-mbta-m2-dev` | [infra/m2_processor.yaml](../infra/m2_processor.yaml) | Member 2 | `CREATE_COMPLETE` |
| `theclouders-mbta-m3-monitoring` | [monitoring/monitoring.yaml](../monitoring/monitoring.yaml) | Member 3 | `CREATE_COMPLETE` |

All four stacks and their resources carry the tags `Project=TheCloudersMBTA` and `Environment=dev`.

> **Shared account.** The AWS account is shared with ThinkAlpha. Create, change, or delete only `theclouders-mbta-*` resources. Never touch other resources, even to fix a name conflict. If a command reports that a name already exists, stop and ask the account owner.

## Demo day quick reference

### Final demo checklist

Before the demo:

- [ ] A Python 3.12 environment with both requirement files. The global Python on the demo laptop is not enough: the guard needs `cfn-lint`, and the dashboard needs Streamlit and pandas.

  ```powershell
  py -3.12 -m venv .venv; .\.venv\Scripts\Activate.ps1
  python -m pip install -r requirements-dev.txt -r dashboard/requirements.txt
  ```

- [ ] `aws login --profile mbta-aws`, then the [section 0](#0-session-variables-and-account-check) block. `Confirm-MbtaAccount -NoBuild` prints *Verified the approved MBTA account …*.
- [ ] The four stacks are complete, the schedule is `ENABLED`, and all six alarms are `OK` (the **Start** commands below).
- [ ] The change set `mbta-disable-schedule-after-demo` on `theclouders-mbta-dev` is `AVAILABLE`. It was prepared on 5 December 2026 to stop the schedule after the demo. **Do not execute it before the demo.**
- [ ] The Streamlit caption says *Source: DynamoDB `theclouders-mbta-m2-dev-latest` (ap-southeast-2)*, the vehicle count is above 0, and the newest position is less than 2 minutes old.
- [ ] Browser tabs are open: the CloudFormation stack list, the CloudWatch dashboard `theclouders-mbta-m3-monitoring-pipeline`, the raw S3 bucket, the `latest` DynamoDB table, and Streamlit.
- [ ] The demo time is outside 01:00–05:00 Boston time (13:00–17:00 in Vietnam). MBTA runs almost no service then, so the map would be nearly empty.

During the demo, follow the order in [section 7](#7-present-the-dashboard).

After the demo:

- [ ] Stop Streamlit and stop the schedule (**Stop** below). The last command prints `DISABLED`.
- [ ] Within 5 minutes, `…-collector-not-collecting` goes to ALARM. That is expected.
- [ ] Follow the [cost cleanup plan](cost_cleanup_plan.md). Delete stacks only with the account owner's approval.

**Start.** The schedule is already enabled. Section 0 defines the variables and functions.

```powershell
'theclouders-mbta-artifacts', 'theclouders-mbta-dev', 'theclouders-mbta-m2-dev', 'theclouders-mbta-m3-monitoring' |
  ForEach-Object { aws cloudformation describe-stacks --stack-name $_ @MbtaAws --query 'Stacks[0].[StackName,StackStatus]' --output text }
aws scheduler get-schedule --name theclouders-mbta-dev-vehicles --group-name theclouders-mbta-dev-vehicles @MbtaAws --query State --output text
aws cloudwatch describe-alarms --alarm-name-prefix theclouders-mbta-m3-monitoring @MbtaAws --query 'MetricAlarms[].[AlarmName,StateValue]' --output table
aws cloudformation list-change-sets --stack-name theclouders-mbta-dev @MbtaAws --query 'Summaries[].[ChangeSetName,ExecutionStatus]' --output table
$env:SOURCE = 'dynamodb'; $env:AWS_PROFILE = 'mbta-aws'
streamlit run dashboard/app.py
```

If the schedule shows `DISABLED`, run `Set-MbtaSchedule ENABLED` and wait two minutes before presenting.

**Stop, right after the demo.** Press Ctrl+C in the Streamlit window, then run:

```powershell
Invoke-ReviewedChangeSet theclouders-mbta-dev stack-update-complete mbta-disable-schedule-after-demo
aws scheduler get-schedule --name theclouders-mbta-dev-vehicles --group-name theclouders-mbta-dev-vehicles @MbtaAws --query State --output text
```

The table must show exactly one row: `Modify | Schedule | AWS::Scheduler::Schedule | False`. Type `yes`, and the last command prints `DISABLED`. If the change set is gone, run `Set-MbtaSchedule DISABLED` instead; any other update to the stack removes it. Without the section 0 functions, use the [plain commands in the cost cleanup plan](cost_cleanup_plan.md#1-stop-the-schedule-right-after-the-demo).

The Kinesis shard still costs about US$0.44 a day until the stacks are deleted ([section 9](#9-cost-and-cleanup)).

## 0. Session, variables, and account check

You need AWS CLI v2 and Python 3.12 with `requirements-dev.txt` installed; the deployment guard imports `cfn-lint` from it. SAM CLI is needed only to deploy the collector (section 2). Before deploying any change, run the [local checks](../README.md#local-verification). A collector deployment also needs the build in `.aws-sam/build/`; on a fresh clone, run `sam build --template-file template.yaml --no-cached` first. Starting and stopping the schedule does not need the build.

```powershell
aws login --profile mbta-aws                       # only if the session has expired
$MbtaAws     = @('--profile', 'mbta-aws', '--region', 'ap-southeast-2')
$MbtaTags    = @('Project=TheCloudersMBTA', 'Environment=dev')
$MbtaAccount = aws sts get-caller-identity @MbtaAws --query Account --output text
$Artifacts   = "theclouders-mbta-artifacts-$MbtaAccount-ap-southeast-2"
$RawBucket   = "theclouders-mbta-dev-$MbtaAccount-ap-southeast-2-raw"
$ApiKey      = 'ApiKeyParameter=/theclouders/mbta/api-key'

# -NoBuild skips the check of .aws-sam/build, for commands that do not deploy the collector build.
function Confirm-MbtaAccount([switch]$NoBuild) {
    $Build = if ($NoBuild) { @() } else { @('--check-build') }
    python scripts/verify_deployment_account.py --expected-account $MbtaAccount @Build
    if ($LASTEXITCODE -ne 0) { throw 'Deployment guard failed. Stop.' }
}

# Show a change set (by default the newest one CloudFormation prepared for the stack),
# then run it only after you type yes.
function Invoke-ReviewedChangeSet([string]$Stack, [string]$Wait, [string]$ChangeSet) {
    if (-not $ChangeSet) {
        $ChangeSet = aws cloudformation list-change-sets --stack-name $Stack @MbtaAws `
            --query "sort_by(Summaries[?ExecutionStatus=='AVAILABLE'], &CreationTime)[-1].ChangeSetId" --output text
        if (-not $ChangeSet -or $ChangeSet -eq 'None') { Write-Host "No change set to execute on $Stack."; return }
    }
    aws cloudformation describe-change-set --stack-name $Stack --change-set-name $ChangeSet @MbtaAws `
        --query 'Changes[].ResourceChange.[Action,LogicalResourceId,ResourceType,Replacement]' --output table
    if ($LASTEXITCODE -ne 0) { throw "Change set $ChangeSet was not found on $Stack." }
    if ((Read-Host "Execute this change set on ${Stack}? Type yes") -ne 'yes') { throw 'Not executed.' }
    aws cloudformation execute-change-set --stack-name $Stack --change-set-name $ChangeSet @MbtaAws
    if ($LASTEXITCODE -ne 0) { throw "CloudFormation did not start change set $ChangeSet." }
    aws cloudformation wait $Wait --stack-name $Stack @MbtaAws
    if ($LASTEXITCODE -ne 0) { throw "$Stack did not reach the expected state." }
}

# Enable or disable the one-minute collector schedule through a reviewed change set.
# The change set reuses the deployed template and every other parameter, so only the
# schedule's State changes: no code is redeployed and no SAM build is needed.
function Set-MbtaSchedule([ValidateSet('ENABLED', 'DISABLED')][string]$State) {
    Confirm-MbtaAccount -NoBuild
    $Name = "mbta-schedule-$($State.ToLower())-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
    aws cloudformation create-change-set --stack-name theclouders-mbta-dev --change-set-name $Name @MbtaAws `
      --use-previous-template --capabilities CAPABILITY_NAMED_IAM `
      --parameters "ParameterKey=ScheduleState,ParameterValue=$State" 'ParameterKey=TheCloudersAccountId,UsePreviousValue=true' `
        'ParameterKey=RouteIds,UsePreviousValue=true' 'ParameterKey=ApiKeyParameter,UsePreviousValue=true' `
      --tags 'Key=Project,Value=TheCloudersMBTA' 'Key=Environment,Value=dev' --query Id --output text
    aws cloudformation wait change-set-create-complete --stack-name theclouders-mbta-dev --change-set-name $Name @MbtaAws
    if ($LASTEXITCODE -ne 0) { throw "Change set $Name failed. If the schedule is already $State, there is nothing to change." }
    Invoke-ReviewedChangeSet theclouders-mbta-dev stack-update-complete $Name
    aws scheduler get-schedule --name theclouders-mbta-dev-vehicles --group-name theclouders-mbta-dev-vehicles @MbtaAws --query State --output text
}
```

### Account and Region verification

Run these before any change. All three must pass; if one fails, stop.

| Check | Command | Pass |
| --- | --- | --- |
| Identity | `aws sts get-caller-identity @MbtaAws --query '[Account,Arn]' --output text` | The approved MBTA account (the owner knows the ID; it is never committed) and an `AccountFullAccessRole` session |
| Region | `aws configure get region --profile mbta-aws` | `ap-southeast-2` |
| Guard | `Confirm-MbtaAccount` | *Verified the approved MBTA account for mbta-aws in ap-southeast-2. Stack theclouders-mbta-dev: owned by MBTA.* |

The guard compares the account ID's SHA-256 fingerprint with the one pinned in [scripts/verify_deployment_account.py](../scripts/verify_deployment_account.py), checks STS through the Sydney endpoint, checks the template's account, Region, and naming rules, and refuses a `theclouders-mbta-dev` stack without the MBTA tags.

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
  --parameter-overrides "TheCloudersAccountId=$MbtaAccount" ScheduleState=DISABLED $ApiKey `
  --no-execute-changeset
Invoke-ReviewedChangeSet theclouders-mbta-dev stack-create-complete
$StreamArn = aws cloudformation describe-stacks --stack-name theclouders-mbta-dev @MbtaAws `
  --query "Stacks[0].Outputs[?OutputKey=='StreamArn'].OutputValue" --output text
```

Expect ten `Add` rows, all named `theclouders-mbta-dev-*`. The collector reads the MBTA key from the existing SecureString `/theclouders/mbta/api-key` (1,000 requests per minute). Without a key, replace `$ApiKey` with `ApiKeyParameter=''`: the collector then uses MBTA's anonymous quota (20 requests per minute, enough for one poll a minute) and its role gets no Parameter Store access.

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

Expect seven `Add` rows.

## 4. Monitoring

```powershell
Confirm-MbtaAccount
aws cloudformation deploy @MbtaAws --stack-name theclouders-mbta-m3-monitoring `
  --template-file monitoring/monitoring.yaml --tags @MbtaTags --no-execute-changeset
Invoke-ReviewedChangeSet theclouders-mbta-m3-monitoring stack-create-complete
```

Expect eight `Add` rows: the SNS topic, six alarms, and the dashboard. The `…-collector-not-collecting` alarm goes to ALARM within 5 minutes while the schedule is off. That is expected.

| Alarm (`theclouders-mbta-m3-monitoring-…`) | Fires when |
| --- | --- |
| `collector-not-collecting` | No successful collection in 5 minutes (an empty overnight page still counts as success) |
| `collector-errors` | The collector Lambda failed |
| `processor-errors` | The processor Lambda failed a whole batch |
| `processor-record-failures` | The processor reported a failed record |
| `consumer-lag` | The processor is more than 5 minutes behind the stream |
| `dlq-not-empty` | A record used up its retries and its details are in the DLQ |

The CloudWatch dashboard `theclouders-mbta-m3-monitoring-pipeline` shows the alarm states and the record counts at every stage. Its link is the stack's `DashboardUrl` output.

### Email alerts (SNS)

The alarms publish to the SNS topic `theclouders-mbta-m3-monitoring-alerts`. On 5 December 2026 the topic had **no subscriptions**, so alarms are visible only in the console and no email is sent. To receive email, the owner of the address subscribes it:

```powershell
$TopicArn = aws cloudformation describe-stacks --stack-name theclouders-mbta-m3-monitoring @MbtaAws `
  --query "Stacks[0].Outputs[?OutputKey=='AlertTopicArn'].OutputValue" --output text
aws sns subscribe --topic-arn $TopicArn --protocol email --notification-endpoint '<owner email address>' @MbtaAws
```

The command returns `"SubscriptionArn": "pending confirmation"`. AWS then sends an email from *AWS Notifications* with the subject *AWS Notification - Subscription Confirmation*. The owner must click **Confirm subscription** in that email; the link expires after three days, and no alarm email is delivered before it is clicked. Check the result:

```powershell
aws sns list-subscriptions-by-topic --topic-arn $TopicArn @MbtaAws --query 'Subscriptions[].[Protocol,Endpoint,SubscriptionArn]' --output table
```

A full ARN in the last column means confirmed; `PendingConfirmation` means not yet. To test delivery, force one alarm into ALARM for a moment; CloudWatch sets it back to its real state at the next evaluation, about a minute later:

```powershell
aws cloudwatch set-alarm-state --alarm-name theclouders-mbta-m3-monitoring-collector-errors `
  --state-value ALARM --state-reason 'Email delivery test' @MbtaAws
```

A subscription made this way is not part of the stack, so no redeployment is needed; it is removed together with the topic when the monitoring stack is deleted. To stop the emails, run `aws sns unsubscribe --subscription-arn <full ARN from the table> @MbtaAws`.

## 5. End-to-end check with one manual run

Run the collector once and follow the data through each stage:

```powershell
aws lambda invoke --function-name theclouders-mbta-dev-collector @MbtaAws --cli-read-timeout 70 collector-out.json
Get-Content collector-out.json        # {"pages": 1, "published": <records>}
```

| Stage | Command | Expect |
| --- | --- | --- |
| A. Collector log | `aws logs tail /aws/lambda/theclouders-mbta-dev-collector --since 5m @MbtaAws` | `api_success`, `raw_saved`, `collection_complete` with the same record count |
| B. S3 archive | `aws s3api list-objects-v2 --bucket $RawBucket --prefix raw/vehicle/ @MbtaAws --query 'sort_by(Contents,&LastModified)[-1].[Key,Size]'` | A new `raw/vehicle/YYYY/MM/DD/HH/…json` object |
| C. Kinesis | CloudWatch `AWS/Kinesis` `IncomingRecords` for `theclouders-mbta-dev-vehicles`, or the dashboard's *Records* chart | Equals `published` |
| D. Processor log | `aws logs tail /aws/lambda/theclouders-mbta-m2-dev-consumer --since 5m @MbtaAws` | `batch_complete` with `history_inserted` adding up to `published` and `failed` 0 |
| E. DynamoDB | `aws dynamodb scan --table-name theclouders-mbta-m2-dev-latest --select COUNT @MbtaAws` (and `-history`) | Counts above 0 |
| F. Dashboard | [Section 7](#7-present-the-dashboard) | Caption names the DynamoDB table; vehicles on the map |
| G. Monitoring | `aws cloudwatch describe-alarms --alarm-name-prefix theclouders-mbta-m3-monitoring @MbtaAws --query 'MetricAlarms[].[AlarmName,StateValue]' --output table` | All OK except `collector-not-collecting` while the schedule is off |

Between about 01:00 and 05:00 Boston time (13:00 to 17:00 in Vietnam), MBTA runs almost no service, so `published` can be 0. The run still counts as a success (`EmptyCollection=1`).

## 6. Start and stop the schedule

The schedule runs the collector every minute. Change it only through the stack, so CloudFormation keeps the real state:

```powershell
Set-MbtaSchedule ENABLED     # start: only after stages A to E pass
Set-MbtaSchedule DISABLED    # stop: right after the demo
```

Each call creates a change set from the deployed template, changing only the `ScheduleState` parameter. The change set shows one `Modify` row for `Schedule` with no replacement; type `yes` to apply it. No code is redeployed, so neither a SAM build nor a local code change can slip in. The function prints the schedule state at the end. If the schedule is already in the requested state, the change set fails with *didn't contain changes*, and nothing changes. After enabling, `…-collector-not-collecting` returns to OK within 5 minutes. After disabling, it goes to ALARM, which is expected.

For the demo, the stop change set `mbta-disable-schedule-after-demo` was prepared in advance; see the [quick reference](#demo-day-quick-reference).

## 7. Present the dashboard

```powershell
python -m pip install -r dashboard/requirements.txt
$env:SOURCE = 'dynamodb'
$env:AWS_PROFILE = 'mbta-aws'
streamlit run dashboard/app.py
```

Open http://localhost:8501. The caption must say *Source: DynamoDB `theclouders-mbta-m2-dev-latest` (ap-southeast-2)*. Only this mode proves the AWS pipeline; direct MBTA mode shows a warning banner and is for comparison only (`$env:ROUTE_IDS = 'Red,Orange,1'`, `Remove-Item Env:SOURCE`). The `latest` table changes once a minute, when the collector runs.

Suggested demo order:

1. The architecture diagram above, and the four stacks in the CloudFormation console.
2. The CloudWatch dashboard `theclouders-mbta-m3-monitoring-pipeline`: a collector run every minute, and the same record counts at each stage.
3. An S3 raw object, and a `latest` item in the DynamoDB console.
4. The Streamlit dashboard in DynamoDB mode.
5. The failure path: a bad record is retried, sent to the DLQ, and raises alarms ([section 8](#8-controlled-failure-test-optional), or the recorded result below).

### Team member responsibilities

| Member | Part | What they explain |
| --- | --- | --- |
| Member 1 | Collector (`producer/`, `template.yaml`), artifact bucket, deployment guard | Scheduler calls the Lambda once a minute. Each MBTA page is saved to S3 *before* its records go to Kinesis, so any page can be replayed. Records are partitioned by route. Retries are bounded so one bad minute cannot pile up. An empty overnight page is a success, not an error. |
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
- `theclouders-mbta-m2-dev-dlq` holds one message whose `KinesisBatchInfo` start and end sequence equal that number;
- `…-processor-record-failures` and, after SQS reports its metric, `…-dlq-not-empty` go to ALARM.

Afterwards, remove only that test message:

```powershell
$Dlq = aws sqs get-queue-url --queue-name theclouders-mbta-m2-dev-dlq @MbtaAws --query QueueUrl --output text
aws sqs receive-message --queue-url $Dlq --max-number-of-messages 1 --visibility-timeout 60 @MbtaAws
# Check that the body's KinesisBatchInfo names the test sequence number, then:
aws sqs delete-message --queue-url $Dlq --receipt-handle '<ReceiptHandle from the message above>' @MbtaAws
```

The alarms return to OK on their own after 5 to 10 minutes.

## 9. Cost and cleanup

Estimates at Sydney list prices for the observed load (37 to 39 vehicles a minute in Boston's evening). Cost Explorer shows real spend about a day later; filter by the tag `Project=TheCloudersMBTA`.

| State | What costs money | About |
| --- | --- | --- |
| Running (schedule enabled) | Kinesis shard US$0.44 a day, DynamoDB writes about US$0.16 a day, plus small Lambda, S3, CloudWatch, and Scheduler charges | US$0.65 to US$0.80 a day (US$20 to US$24 a month) |
| Paused (schedule disabled) | The Kinesis shard, alarms, and stored data | About US$0.45 to US$0.50 a day |
| Stacks deleted | Retained tables and buckets (storage only) | Cents a month |

The AWS account's budget is shared with ThinkAlpha; running the pipeline continuously costs more than a US$10 monthly budget.

The [cost cleanup plan](cost_cleanup_plan.md) lists what keeps costing money, what can stay, and how to remove the rest after the demo: stop the schedule first, then, with the account owner's approval, delete the stacks in reverse order.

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

### Final acceptance check (02:41 to 02:43 UTC)

| Item | Observed |
| --- | --- |
| Alarms | All six `OK`. Alarm history for `processor-record-failures`: OK → ALARM at 02:27:24, ALARM → OK at 02:32:24. For `dlq-not-empty`: OK → ALARM at 02:28:45, ALARM → OK at 02:35:45. The other four have stayed `OK` since their first evaluation (02:24 to 02:25) |
| SNS | Topic `theclouders-mbta-m3-monitoring-alerts`: 0 subscriptions (0 confirmed, 0 pending). Alarm actions reach the topic, but **no email is delivered** until an owner subscribes and confirms ([procedure](#email-alerts-sns)) |
| Scheduler | `ENABLED`, `rate(1 minute)`. Collector: 10 runs in the 10 minutes before 02:42, 0 failures; Lambda `Errors` 0 |
| Latest collection | 02:41:55 UTC, 37 records, 1 page, `empty` false |
| S3 | Newest object `raw/vehicle/2026/12/05/02/vehicle_024153_<request-id>_000.json`, 71,252 bytes, written 02:41:56 UTC |
| Kinesis | `IncomingRecords` per 5 minutes: 38 (the manual run plus the test record), then 185, 189, 189 |
| Processor | 11 batches in the 10 minutes before 02:43: 415 received, 415 inserted, 0 failed |
| DynamoDB | `latest` 39 vehicles, newest `collected_at` 02:42:53 UTC; `history` 637 items |
| DLQ | Empty |
| Stacks | `theclouders-mbta-artifacts` `CREATE_COMPLETE`, `theclouders-mbta-dev` `UPDATE_COMPLETE`, `theclouders-mbta-m2-dev` `CREATE_COMPLETE`, `theclouders-mbta-m3-monitoring` `CREATE_COMPLETE` |

The schedule was left enabled for the demo rehearsal.

### Demo preparation check (5 December 2026, 02:55 to 03:20 UTC)

No stack was deployed or updated, and the schedule stayed `ENABLED`.

| Item | Observed |
| --- | --- |
| Dashboard in a browser | Streamlit with `SOURCE=dynamodb` and `AWS_PROFILE=mbta-aws`, opened in headless Chromium. Caption *Source: DynamoDB `theclouders-mbta-m2-dev-latest` (ap-southeast-2)*. First load: 38 vehicles, 3 routes, newest position 63 s old. 70 s later, after the next collector run: 39 vehicles, newest position 15 s old, 72 % of positions under 60 s old. Vehicle dots and trails on the map; the event feed listed bunching on bus route 1 and Red and Orange Line departures. 0 console errors, 0 failed requests, no Streamlit error or warning |
| Map background | In headless Chromium, the Carto street map loaded its style but drew no street tiles, so vehicles appeared on a dark background. Headless browsers often lack WebGL, so this is probably not an app fault. **Check the street map in a normal browser before presenting** |
| Stop command | Change set `mbta-disable-schedule-after-demo` created on `theclouders-mbta-dev` and **not executed**: one row, `Modify` `Schedule` (`AWS::Scheduler::Schedule`), property `State`, replacement `False`; `ScheduleState` `DISABLED`; other parameters and the template unchanged. `Invoke-ReviewedChangeSet` was run against it and declined at the prompt; the schedule stayed `ENABLED` |
| Deployment guard | Passes with and without `--check-build` |
| Earlier bootstrap stacks | `theclouders-bootstrap-identity-dev` and `theclouders-mbta-bootstrap-dev` are from a first bootstrap attempt on 30 November 2026. The four MBTA stacks do not use them ([details](cost_cleanup_plan.md#earlier-bootstrap-stacks)) |

Stop the schedule right after the demo with the **Stop** commands in the [quick reference](#demo-day-quick-reference).
