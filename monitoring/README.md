# Monitoring (Member 3)

[monitoring.yaml](monitoring.yaml) is a CloudFormation template that creates:

- the CloudWatch dashboard `mbta-pipeline`, with four charts: Kinesis incoming records, Lambda invocations, Lambda errors, and DynamoDB writes.
- three alarms that send email through the SNS topic `mbta-alerts`:
  - `mbta-collector-stopped`: no records reached Kinesis for 5 minutes.
  - `mbta-collector-errors`: the collector Lambda had errors.
  - `mbta-processor-errors`: the processor Lambda had errors.

The default parameters match the deployed stacks: `theclouders-mbta-dev` (Member 1) and `theclouders-mbta-m2-dev` (Member 2).

## Deploy

Deploy after both stacks exist, in the same Region:

```sh
aws cloudformation deploy \
  --region ap-southeast-2 \
  --stack-name theclouders-mbta-m3-monitoring \
  --template-file monitoring/monitoring.yaml \
  --tags Project=TheClouders Workload=MBTA \
  --parameter-overrides AlertEmail=<your-email>
```

Then click "Confirm subscription" in the email from AWS.

`mbta-collector-stopped` stays in ALARM while the collector schedule is disabled. That is expected.

To delete it: `aws cloudformation delete-stack --region ap-southeast-2 --stack-name theclouders-mbta-m3-monitoring`
