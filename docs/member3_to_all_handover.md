# Member 3 handover to the team: deploying the pipeline to AWS, end to end

This guide puts the whole pipeline on AWS in the right order and shows how to check each step. Member 1's collector and Member 2's processor are deployed with their own procedures, which this guide links to rather than repeats. Member 3's parts are the CloudWatch monitoring stack and the dashboard.

```text
MBTA API → M1 collector Lambda → Kinesis → M2 processor Lambda → DynamoDB → M3 dashboard
                     └────────────── CloudWatch metrics ──────────────┘→ M3 alarms + CloudWatch dashboard
```

**Member 1 owns the AWS account and runs every deployment command in this guide.** Members 2 and 3 do not need AWS access to deploy. They prepare their parts, hand them to Member 1, and check the results with Member 1.

| Member | Prepares and hands to Member 1 | Does in AWS |
| --- | --- | --- |
| Member 1 (AWS owner) | Collector stack | Runs every deploy, test and teardown step below |
| Member 2 | `processor.zip`, built from `processor/`, and the [processor template](../infra/m2_processor.yaml) | Nothing; checks that the tables fill up in step 4 |
| Member 3 | The [monitoring template](../monitoring/monitoring.yaml) and, optionally, an email address for alerts | Nothing; confirms the alert email in step 3 if one was given, and runs the dashboard against the tables in step 6 |

Everything runs in **Sydney (`ap-southeast-2`)** in the approved MBTA account, which is shared with ThinkAlpha. Every MBTA stack name starts with `theclouders-mbta-`, and stacks carry the tags `Project=TheCloudersMBTA` and `Environment=dev`. The [demo runbook](demo_runbook.md) has the exact commands that were used for the first deployment.

## Before you start

**Approval comes first.** [docs/deployment.md](deployment.md) sets the rules. Each deployment waits until the operator approves creating resources and the deployment guard passes. The account is shared with ThinkAlpha: create, change or delete only MBTA resources (the `theclouders-mbta-*` stacks and what they contain), and never touch ThinkAlpha resources.

**Tools**, on Member 1's computer:

| Tool | Needed for | Check |
| --- | --- | --- |
| AWS CLI v2 | every step | `aws --version` |
| AWS SAM CLI | step 1 (collector) | `sam --version` |
| Python 3.12 | packaging and the dashboard | `python --version` |
| The `mbta-aws` profile, signed in with `aws login --profile mbta-aws` | every step | `aws sts get-caller-identity --profile mbta-aws` shows the approved account ID, and the [deployment guard](deployment.md#rules-for-every-deployment) passes |

Then set these once in PowerShell. Every command below uses them:

```powershell
$MbtaAws = @('--profile', 'mbta-aws', '--region', 'ap-southeast-2')
$MbtaTags = @('--tags', 'Project=TheCloudersMBTA', 'Environment=dev')
```

## The order

| Step | Runs it | Helps | What gets created | Done when |
| --- | --- | --- | --- | --- |
| 1. Collector stack, schedule off | Member 1 | | Kinesis stream, S3 raw archive, collector Lambda | Stack is `CREATE_COMPLETE` |
| 2. Processor stack | Member 1 | Member 2 provides `processor.zip` | Processor Lambda, `history` and `latest` tables | Stack is `CREATE_COMPLETE` |
| 3. Monitoring stack | Member 1 | Member 3 gives an alert email if wanted, and confirms it | 6 alarms, SNS topic, CloudWatch dashboard `theclouders-mbta-m3-monitoring-pipeline` | Stack is `CREATE_COMPLETE`; email confirmed if one was given |
| 4. Smoke test | Member 1 | All watch their own stage | One manual collector run | Rows appear in both tables |
| 5. Turn the schedule on | Member 1 | | Collector runs every minute | Kinesis records arrive every minute |
| 6. Dashboard on the real data | Member 3 | Member 1 gives read access to the `latest` table | Nothing new in AWS | Vehicle count matches MBTA mode with `ROUTE_IDS=Red,Orange,1` |
| 7. Tear down after the demo | Member 1 | | Removes the stacks | No running cost left |

Monitoring (step 3) goes before the smoke test so the alarms and charts are already watching when data first flows.

## Step 1: collector stack (Member 1)

Follow [docs/deployment.md → SAM deployment procedure](deployment.md#sam-deployment-procedure). It pins the account, runs the account guard, and deploys through a reviewed change set with **`ScheduleState=DISABLED`**.

Check it worked, and get the stream ARN for step 2:

```powershell
aws cloudformation describe-stacks --stack-name theclouders-mbta-dev @MbtaAws `
  --query "Stacks[0].[StackStatus, Outputs[?OutputKey=='StreamArn'].OutputValue | [0]]"
```

## Step 2: processor stack (Member 1, with Member 2's package)

Member 1 builds the processor zip with the packaging script, which includes only the four modules the Lambda imports and names the S3 key after the zip's hash. Member 1 follows [processor/README.md → Deployment](../processor/README.md#deployment--raw-replay). In short:

```powershell
$Package = python scripts/package_processor.py --output processor.zip | ConvertFrom-Json
aws s3 cp processor.zip "s3://<ARTIFACT_BUCKET>/$($Package.key)" @MbtaAws

aws cloudformation deploy @MbtaAws @MbtaTags `
  --template-file infra/m2_processor.yaml `
  --stack-name theclouders-mbta-m2-dev `
  --capabilities CAPABILITY_NAMED_IAM --no-execute-changeset `
  --parameter-overrides StreamArn=<StreamArn from step 1> ProcessorCodeBucket=<ARTIFACT_BUCKET> "ProcessorCodeKey=$($Package.key)"
```

`<ARTIFACT_BUCKET>` is the MBTA artifact bucket, `theclouders-mbta-artifacts-<account-id>-ap-southeast-2`. Review the change set, then execute it.

Check it worked:

```powershell
aws cloudformation describe-stacks --stack-name theclouders-mbta-m2-dev @MbtaAws --query "Stacks[0].[StackStatus, Outputs]"
```

The table names should be `theclouders-mbta-m2-dev-history` and `theclouders-mbta-m2-dev-latest`. The dashboard and the alarms expect these names.

## Step 3: monitoring stack (Member 1, with Member 3)

[monitoring/monitoring.yaml](../monitoring/monitoring.yaml) creates:

Every name starts with the stack name, `theclouders-mbta-m3-monitoring`:

| Resource | What it does |
| --- | --- |
| Alarm `…-collector-not-collecting` | No successful collection in 5 minutes. Uses the collector's `CollectionSucceeded` metric, which is also 1 for empty overnight pages, so it fires only when collection really stops |
| Alarm `…-collector-errors` | The collector Lambda failed in the last 5 minutes |
| Alarm `…-processor-errors` | The processor Lambda failed a whole batch in the last 5 minutes |
| Alarm `…-processor-record-failures` | The processor reported at least one failed record (bad data or a write error) |
| Alarm `…-consumer-lag` | The processor is more than 5 minutes behind the stream (`IteratorAge`) |
| Alarm `…-dlq-not-empty` | A record used up its retries and its failure details are in the processor DLQ |
| SNS topic `…-alerts` | Sends alarm emails, if `AlertEmail` was given |
| CloudWatch dashboard `…-pipeline` | Alarm status, collector runs, records at each stage, failures and DLQ, consumer lag, DynamoDB writes, Scheduler invocations |

Its defaults already match the names from steps 1 and 2. `AlertEmail` is optional; without it, the alarms show in the console only. It creates no IAM resources, so it needs no `--capabilities`.

Check the template first, then deploy:

```powershell
cfn-lint monitoring/monitoring.yaml

aws cloudformation deploy @MbtaAws @MbtaTags `
  --template-file monitoring/monitoring.yaml `
  --stack-name theclouders-mbta-m3-monitoring --no-execute-changeset
# Optional email alerts: add  --parameter-overrides AlertEmail=<address, with its owner's consent>
```

Then:

1. **If an email was given, its owner opens the email from AWS Notifications and clicks "Confirm subscription".** Without this, no alarm emails arrive.
2. Get the dashboard link:
   ```powershell
   aws cloudformation describe-stacks --stack-name theclouders-mbta-m3-monitoring @MbtaAws --query "Stacks[0].Outputs"
   ```
3. Expect `theclouders-mbta-m3-monitoring-collector-not-collecting` to go into **ALARM** within about 5 minutes. This is correct: the schedule is still off, so no collection succeeds. It clears by itself after step 5.

To send alerts to more people, add subscribers to the `theclouders-mbta-m3-monitoring-alerts` topic in the SNS console.

## Step 4: smoke test (Member 1, everyone watching)

Following the [deployment rules](deployment.md#rules-for-every-deployment), run the collector **once** by hand:

```powershell
aws lambda invoke --function-name theclouders-mbta-dev-collector @MbtaAws smoke.json
Get-Content smoke.json
```

Within a minute, check each stage:

| Stage | How to check | Expect |
| --- | --- | --- |
| S3 archive | `aws s3 ls "s3://theclouders-mbta-dev-<account-id>-ap-southeast-2-raw/raw/vehicle/" --recursive @MbtaAws` | A new object |
| Kinesis | CloudWatch dashboard `theclouders-mbta-m3-monitoring-pipeline`, *Records* chart | `IncomingRecords` equals the collector's `RecordsPublished` |
| Processor | Same dashboard, *Records* and *Processor failures* charts | `HistoryInserted` matches, and `RecordsFailed` stays at 0 |
| `latest` table | `aws dynamodb scan --table-name theclouders-mbta-m2-dev-latest --select COUNT @MbtaAws` | Count above 0 (with the default routes Red, Orange and bus 1, roughly 30 to 90 in Boston's daytime) |
| `history` table | `aws dynamodb scan --table-name theclouders-mbta-m2-dev-history --select COUNT @MbtaAws` | Count above 0 |

If a stage fails, see [Troubleshooting](#troubleshooting) and the [collector runbook](runbook.md).

## Step 5: turn the schedule on (Member 1)

After approval, deploy a change set with **`ScheduleState=ENABLED`**, using the same procedure as step 1. The collector then runs every minute.

Check: within 5 minutes, the *Collector runs* chart shows a success every minute and `…-collector-not-collecting` returns to **OK**.

## Step 6: dashboard on the real data (Member 3)

The dashboard does not need to be deployed to AWS. It only reads from it. Member 1 gives Member 3 read access to the `latest` table (the policy below), set up as an AWS profile on Member 3's laptop. Member 3 then runs:

```powershell
python -m pip install -r dashboard/requirements.txt
$env:SOURCE = "dynamodb"
$env:AWS_PROFILE = "<profile Member 1 set up>"
streamlit run dashboard/app.py
```

Open http://localhost:8501. The caption under the title should say *Source: DynamoDB `theclouders-mbta-m2-dev-latest` (ap-southeast-2)*.

**Check it matches the source.** Note *Vehicles on the road*, then stop the app, clear `SOURCE` (`Remove-Item Env:SOURCE`), set `$env:ROUTE_IDS = "Red,Orange,1"` so direct mode reads the same routes as the collector, run it again, and compare. Direct mode shows a warning banner, because it bypasses AWS and is not evidence that the pipeline works. The two counts should be close. The DynamoDB count can lag by up to a minute, because the table only changes when the collector runs. If DynamoDB shows far fewer, see [Troubleshooting](#troubleshooting).

The dashboard only needs `dynamodb:Scan` on the `latest` table, so Member 1 should give Member 3 a role or user with just that permission:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": "dynamodb:Scan",
    "Resource": "arn:aws:dynamodb:ap-southeast-2:<account-id>:table/theclouders-mbta-m2-dev-latest"
  }]
}
```

### Optional: put the dashboard online

| Option | Effort | Cost | Notes |
| --- | --- | --- | --- |
| Run it on a laptop during the demo | none | free | Others on the same Wi-Fi can open `http://<laptop-IP>:8501` |
| Streamlit Community Cloud | about 10 min | free | Deploy `dashboard/app.py` from the GitHub repo. Reads the MBTA API by default; to read DynamoDB, add `SOURCE`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` (of a user with only the policy above) as app secrets. The app sleeps when unused, so open it a few minutes before presenting. |
| EC2 (`t4g.small` or similar) | about 1 hour | a few US$ a month | Attach an instance role with the policy above, open port 8501 to your IPs only, and run the same commands. Stop the instance after the demo. |

Avoid **AWS App Runner**. Community reports say it does not support WebSockets, which Streamlit needs, so the page loads forever. ECS behind an Application Load Balancer works, but it is more setup than this project needs.

## Step 7: tear down after the demo (Member 1)

**The Kinesis shard costs about US$13.25 per 30 days even with the schedule off** ([docs/deployment.md → cost](deployment.md#sydney-cost-estimate)), so remove the stacks when the project is done. Delete in reverse order:

```powershell
# 1. Stop new data: Member 1 sets ScheduleState=DISABLED (same procedure as step 1).
# 2. Monitoring
aws cloudformation delete-stack --stack-name theclouders-mbta-m3-monitoring @MbtaAws
aws cloudformation wait stack-delete-complete --stack-name theclouders-mbta-m3-monitoring @MbtaAws
# 3. Processor
aws cloudformation delete-stack --stack-name theclouders-mbta-m2-dev @MbtaAws
aws cloudformation wait stack-delete-complete --stack-name theclouders-mbta-m2-dev @MbtaAws
# 4. Collector, with approval
aws cloudformation delete-stack --stack-name theclouders-mbta-dev @MbtaAws
aws cloudformation wait stack-delete-complete --stack-name theclouders-mbta-dev @MbtaAws
```

**Retained resources are not removed by stack deletion.** The two DynamoDB tables, the S3 raw bucket and the artifact bucket have `DeletionPolicy: RetainExceptOnCreate`, so they stay, and keep costing storage, after their stacks are gone. Delete them by hand, with the owner's approval, once nobody needs the data:

```powershell
aws dynamodb delete-table --table-name theclouders-mbta-m2-dev-history @MbtaAws
aws dynamodb delete-table --table-name theclouders-mbta-m2-dev-latest @MbtaAws
# The raw bucket is versioned: empty every version first (console: Empty bucket), then delete it.
```

## What it costs

| Part | Monthly, Sydney list prices |
| --- | --- |
| Collector (M1) | about US$14.17, mostly the Kinesis shard ([details](deployment.md#sydney-cost-estimate)) |
| Processor writes (M2) | about US$4 to US$11 for writes, including the `RouteIndex` index; small Lambda costs; history expires after 7 days ([details](deployment.md#sydney-cost-estimate)) |
| Monitoring (M3) | 6 alarms at about US$0.10 each, one dashboard and eight custom metrics, partly inside CloudWatch's free tier, which ThinkAlpha shares. SNS email is free at this volume. Around US$1 to US$6. |
| Dashboard | free on a laptop or Community Cloud; a small EC2 instance adds a few US$ while running |

## Troubleshooting

| Symptom | Likely cause | What to do |
| --- | --- | --- |
| The deployment guard reports *not the approved MBTA deployment account* or *differs from the approved MBTA account* | Wrong account ID, or `mbta-aws` signed in to another account | Stop. Do not deploy. Sign in again with `aws login --profile mbta-aws`, then see [docs/deployment.md](deployment.md#readiness). |
| The deployment guard reports *exists without the MBTA ownership tags* | A stack with the collector's name belongs to another workload | Stop. Do not deploy over it. Ask the account owner. |
| No alarm emails at all | Subscription not confirmed | Find the AWS Notifications email (check spam) and click *Confirm subscription*. |
| `…-collector-not-collecting` stays in ALARM after step 5 | Schedule still disabled, or the collector is failing | Check the schedule state, then `…-collector-errors` and the collector log group `/aws/lambda/theclouders-mbta-dev-collector`. |
| `…-processor-errors` or `…-processor-record-failures` fires | The processor cannot read the stream, write the tables, or parse a record | Check `/aws/lambda/theclouders-mbta-m2-dev-consumer` for `record_validation_failed` or `record_processing_failed`, and the `StreamArn` parameter. |
| `…-dlq-not-empty` fires | A record failed three times and was skipped | Read the message in `theclouders-mbta-m2-dev-dlq`: it names the shard and sequence numbers. Fix the cause, replay from S3 with `processor/reprocess_raw.py`, then delete only that message. |
| Dashboard: *Could not load vehicles: … AccessDenied* | Credentials lack `dynamodb:Scan` on the `latest` table | Ask Member 1 to attach the policy in step 6, and check `AWS_PROFILE`. |
| Dashboard: *Could not load vehicles: … ResourceNotFoundException* | Wrong table name or Region | Check `DYNAMODB_TABLE` and `AWS_REGION` (defaults: `theclouders-mbta-m2-dev-latest`, `ap-southeast-2`). |
| Dashboard: *No vehicles right now* | No rows updated in the last 10 minutes | The schedule is off, the pipeline stopped, or it is Boston's overnight gap (about 01:00 to 05:00 Boston time). Check the `…-pipeline` charts. |
| Dashboard in DynamoDB mode shows far fewer vehicles than MBTA mode | The collector fetches only some routes, or it is failing on some pages | Compare with the collector's `collection_complete` log line ([runbook](runbook.md)). |
| Monitoring deploy fails with *already exists* | Another stack already owns a name in the `theclouders-mbta-m3-monitoring-` namespace | Stop. Do not delete it. Find its owner first. |

## Where to find more

- [docs/member3_dashboard.md](member3_dashboard.md): what the dashboard shows and how each number is calculated
- [dashboard/README.md](../dashboard/README.md) and [monitoring/README.md](../monitoring/README.md): run and deploy notes for each part
- [docs/deployment.md](deployment.md) and [docs/runbook.md](runbook.md): Member 1's account rules, deployment procedure and runbook
- [processor/README.md](../processor/README.md) and [docs/member3_handover.md](member3_handover.md): Member 2's deployment and table schema
