# Cost cleanup plan

How to stop the MBTA pipeline costing money after the demo. Every command is PowerShell, uses only the `mbta-aws` profile in `ap-southeast-2`, and touches only `theclouders-mbta-*` resources. The AWS account is shared with ThinkAlpha, so never change or delete anything outside that namespace.

| State | About | What still costs money |
| --- | --- | --- |
| Schedule enabled | US$0.65 to US$0.80 a day | Kinesis shard, DynamoDB writes, and small Lambda, S3, CloudWatch, and Scheduler charges |
| Schedule disabled | US$0.45 to US$0.50 a day | Kinesis shard, alarms, and stored data |
| Stacks deleted | Cents a month | Retained tables and buckets |

The figures are estimates at Sydney list prices; see [cost and cleanup](demo_runbook.md#9-cost-and-cleanup). Stopping the schedule does not stop the shard charge. Only deleting the collector stack does.

## 1. Stop the schedule right after the demo

This changes one property and deletes nothing.

```powershell
$Aws = '--profile', 'mbta-aws', '--region', 'ap-southeast-2'
$Name = 'mbta-disable-schedule-after-demo'
```

Check whether the prepared change set still exists:

```powershell
aws cloudformation list-change-sets --stack-name theclouders-mbta-dev @Aws --query 'Summaries[].[ChangeSetName,ExecutionStatus]' --output table
```

Any other update to the stack removes it. If it is not in the list, create a new one that reuses the deployed template and changes only the schedule:

```powershell
$Name = 'mbta-stop-schedule'
aws cloudformation create-change-set --stack-name theclouders-mbta-dev --change-set-name $Name @Aws `
  --use-previous-template --capabilities CAPABILITY_NAMED_IAM `
  --parameters 'ParameterKey=ScheduleState,ParameterValue=DISABLED' 'ParameterKey=TheCloudersAccountId,UsePreviousValue=true' `
    'ParameterKey=RouteIds,UsePreviousValue=true' 'ParameterKey=ApiKeyParameter,UsePreviousValue=true' `
  --tags 'Key=Project,Value=TheCloudersMBTA' 'Key=Environment,Value=dev'
aws cloudformation wait change-set-create-complete --stack-name theclouders-mbta-dev --change-set-name $Name @Aws
```

Review it:

```powershell
aws cloudformation describe-change-set --stack-name theclouders-mbta-dev --change-set-name $Name @Aws `
  --query 'Changes[].ResourceChange.[Action,LogicalResourceId,ResourceType,Replacement]' --output table
```

Continue only if it shows exactly one row: `Modify | Schedule | AWS::Scheduler::Schedule | False`.

```powershell
aws cloudformation execute-change-set --stack-name theclouders-mbta-dev --change-set-name $Name @Aws
aws cloudformation wait stack-update-complete --stack-name theclouders-mbta-dev @Aws
aws scheduler get-schedule --name theclouders-mbta-dev-vehicles --group-name theclouders-mbta-dev-vehicles @Aws --query State --output text
```

The last command prints `DISABLED`. Within about 5 minutes the alarm `theclouders-mbta-m3-monitoring-collector-not-collecting` goes to ALARM. That is expected.

## 2. Save the evidence first

Deleting the stacks removes the logs, alarms, CloudWatch dashboard, stream, and dead-letter queue. Before that, save what you still need, such as screenshots of the dashboard and alarms, log lines from a run, and item counts.

## 3. Delete the stacks

**Get the account owner's approval first. Deletion cannot be undone.** Delete in this order, because the processor reads the collector's stream and the monitoring stack watches both:

| Order | Stack | Removed | Kept |
| --- | --- | --- | --- |
| 1 | `theclouders-mbta-m3-monitoring` | Dashboard, six alarms, SNS topic and its subscriptions | Nothing |
| 2 | `theclouders-mbta-m2-dev` | Processor, event source mapping, role, dead-letter queue, log group | `history` and `latest` tables |
| 3 | `theclouders-mbta-dev` | Schedule, collector, roles, log group, Kinesis stream (ends the shard charge) | Raw bucket and its policy |
| 4 | `theclouders-mbta-artifacts` | Bucket policy | Artifact bucket |

```powershell
foreach ($Stack in 'theclouders-mbta-m3-monitoring', 'theclouders-mbta-m2-dev', 'theclouders-mbta-dev', 'theclouders-mbta-artifacts') {
    if ((Read-Host "Delete $Stack? Type the stack name") -ne $Stack) { break }
    aws cloudformation delete-stack --stack-name $Stack @Aws
    aws cloudformation wait stack-delete-complete --stack-name $Stack @Aws
    if ($LASTEXITCODE -ne 0) { Write-Host "$Stack was not deleted. Read its stack events."; break }
}
```

## 4. Retained resources

| Resource | What happens if you leave it |
| --- | --- |
| `theclouders-mbta-m2-dev-history` table | TTL still deletes items 7 days after collection, so it empties itself |
| `theclouders-mbta-m2-dev-latest` table | Keeps one small item per vehicle |
| `theclouders-mbta-dev-<account-id>-ap-southeast-2-raw` bucket | Objects expire after 30 days, and old versions 30 days after that |
| `theclouders-mbta-artifacts-<account-id>-ap-southeast-2` bucket | Objects expire after 30 days. Its HTTPS-only policy goes with the stack; encryption and the public-access blocks stay |

To remove the tables, with the owner's approval:

```powershell
aws dynamodb delete-table --table-name theclouders-mbta-m2-dev-history @Aws
aws dynamodb delete-table --table-name theclouders-mbta-m2-dev-latest @Aws
```

To remove a bucket, use **Empty** and then **Delete** in the S3 console. **Empty** also removes old object versions.

A new deployment uses the same names, so it fails while any of these four resources still exists.

The API key parameter `/theclouders/mbta/api-key` was created outside the stacks and stays. A Standard parameter has no storage charge.

## Earlier bootstrap stacks

Two stacks remain from a first bootstrap attempt on 30 November 2026. The four MBTA stacks do not use them. State on 8 December 2026:

| Stack | State | Contents |
| --- | --- | --- |
| `theclouders-bootstrap-identity-dev` | `CREATE_COMPLETE` | One IAM managed policy (`ApplicationPermissionsBoundary`) and one IAM role (`BootstrapExecutionRole`) |
| `theclouders-mbta-bootstrap-dev` | `REVIEW_IN_PROGRESS` | No resources. One change set, `bootstrap-review-20261130-01`, never executed |

Neither costs money. Do not execute the old change set. Whether to remove the stacks is the account owner's decision.
