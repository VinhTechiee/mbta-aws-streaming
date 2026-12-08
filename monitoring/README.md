# Monitoring (Member 3)

[monitoring.yaml](monitoring.yaml) is a CloudFormation template for the stack `theclouders-mbta-m3-monitoring`. Every name it creates starts with the stack name, because the AWS account is shared with ThinkAlpha. It creates:

- the CloudWatch dashboard `theclouders-mbta-m3-monitoring-pipeline`: alarm status, collector runs, records at each stage (published, in Kinesis, received, stored), processor failures and the DLQ, consumer lag, DynamoDB writes, and Scheduler invocations.
- six alarms that notify the SNS topic `theclouders-mbta-m3-monitoring-alerts`:
  - `…-collector-not-collecting`: no successful collection in 5 minutes (custom metric `TheCloudersMBTA/Collector` `CollectionSucceeded`; missing data counts as failure).
  - `…-collector-errors`: the collector Lambda failed.
  - `…-processor-errors`: the processor Lambda failed a whole batch.
  - `…-processor-record-failures`: the processor reported a failed record (custom metric `TheCloudersMBTA/Processor` `RecordsFailed`).
  - `…-consumer-lag`: the processor's `IteratorAge` is over `MaxConsumerLagSeconds` (default 300).
  - `…-dlq-not-empty`: a record used up its retries and its details are in `theclouders-mbta-m2-dev-dlq`.

The default parameters match the stacks `theclouders-mbta-dev` (Member 1) and `theclouders-mbta-m2-dev` (Member 2). `AlertEmail` is optional.

## Deploy

Deploy after both stacks exist, in Sydney, after the [deployment guard](../docs/deployment.md#rules-for-every-deployment) passes:

```powershell
aws cloudformation deploy --profile mbta-aws --region ap-southeast-2 `
  --stack-name theclouders-mbta-m3-monitoring `
  --template-file monitoring/monitoring.yaml `
  --tags Project=TheCloudersMBTA Environment=dev `
  --no-execute-changeset
```

Review the change set, then execute it. To get email alerts, add `--parameter-overrides AlertEmail=<address>` with the address owner's consent; they must click **Confirm subscription** in the email from AWS before alerts arrive.

`…-collector-not-collecting` stays in ALARM while the collector schedule is disabled. That is expected.

To delete it: `aws cloudformation delete-stack --profile mbta-aws --region ap-southeast-2 --stack-name theclouders-mbta-m3-monitoring`

## Reading the record counts

The custom metrics come from log lines (Embedded Metric Format), and CloudWatch can occasionally count one line twice. Seen on this pipeline: on 7 December 2026 at 18:24 UTC the processor's `HistoryInserted` showed 84 with two samples, from one invocation that logged one line saying 42. The collector's `RecordsPublished` did the same twice on 5 December (34 records in total). No record was duplicated: on 7 December the published total, Kinesis `IncomingRecords`, and the DynamoDB write units were all 50,867.

So treat a small gap between stages as a question, not as lost or duplicated data. Compare the metric's `SampleCount` with the Lambda `Invocations` for that minute, and the log lines with Kinesis `IncomingRecords`.
