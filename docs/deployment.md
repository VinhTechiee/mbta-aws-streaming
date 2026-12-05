# TheClouders MBTA deployment in Sydney

## Readiness

The whole pipeline was deployed on 5 December 2026 and verified end to end with real MBTA data; see the [deployment record](demo_runbook.md#deployment-record). MBTA deploys to the owner's personal AWS account, which it shares with ThinkAlpha. The account is approved for this project, and the MBTA namespace keeps the two workloads apart (see [shared-account isolation](#shared-account-isolation)). `mbta-aws` is the only AWS CLI profile for MBTA work. Each deployment still needs the operator's approval.

| Check | Result |
| --- | --- |
| STS `GetCallerIdentity` | 5 December 2026: `mbta-aws` resolves to the approved shared account in Sydney. |
| Deployment guard | Passed before each of the five deployments on 5 December 2026, and blocked a different account ID in a negative test. |
| Stacks | `theclouders-mbta-artifacts`, `theclouders-mbta-dev`, `theclouders-mbta-m2-dev`, and `theclouders-mbta-m3-monitoring` reached `CREATE_COMPLETE`; the schedule update reached `UPDATE_COMPLETE`. |
| Runtime path | One manual run: 37 records passed through S3, Kinesis, the processor, and both tables, and appeared in the Streamlit dashboard in DynamoDB mode. The schedule has been enabled since 02:28 UTC. |
| Failure path | A labelled bad record was retried, sent to the DLQ, and raised the record-failure and DLQ alarms. |

ThinkAlpha resources in the shared account are out of scope: never modify, import, tag, or delete them.

The SAM build, rendered CloudFormation template, and processor ZIP are reproducible, and the local tests pass. The deployment guard pins the approved account by its SHA-256 fingerprint. See the [live MBTA measurements](mbta_live_capture.md) and [Member 2 handover](member2_handover.md).

## Ownership and IAM

Use the following names and the tags `Project=TheCloudersMBTA` and `Environment=dev` on stacks and taggable resources. The same-account service roles in the templates use IAM path `/theclouders/mbta/`.

| Component | Dedicated name |
| --- | --- |
| Artifact stack and bucket | `theclouders-mbta-artifacts` and `theclouders-mbta-artifacts-<account-id>-ap-southeast-2` ([bootstrap.yaml](../infra/bootstrap.yaml)) |
| Collector CloudFormation stack | `theclouders-mbta-dev` |
| Raw archive | `theclouders-mbta-dev-<account-id>-ap-southeast-2-raw` |
| Stream, Scheduler group and schedule | `theclouders-mbta-dev-vehicles` |
| Lambda and log group | `theclouders-mbta-dev-collector` and `/aws/lambda/theclouders-mbta-dev-collector` |
| Lambda and Scheduler roles | `theclouders-mbta-dev-collector-role` and `theclouders-mbta-dev-scheduler-role` |
| Optional Parameter Store SecureString | `/theclouders/mbta/api-key` |
| Member 2 stack | `theclouders-mbta-m2-dev`: `-consumer` Lambda and role, `-history` and `-latest` tables, `-dlq` queue |
| Member 3 monitoring stack | `theclouders-mbta-m3-monitoring`: `-alerts` topic, `-pipeline` dashboard, six `theclouders-mbta-m3-monitoring-*` alarms |

- **Shared account.** MBTA shares the owner's personal account with ThinkAlpha, so the account boundary does not separate the two workloads. The MBTA namespace does. Create, change, or delete only resources inside it, and leave account-wide settings to the account owner. See [shared-account isolation](#shared-account-isolation).
- **Programmatic access.** `mbta-aws` signs in with a short-lived `aws login --profile mbta-aws` session. CloudFormation deploys with that session's permissions. No separate CloudFormation service role exists yet; the stacks pass no `--role-arn`. A scoped CloudFormation role is a later hardening step that needs the account owner's approval.
- **Runtime permissions.** Each Lambda has its own role under `/theclouders/mbta/`. The collector archives to `raw/vehicle/`, publishes to its stream, writes to its own log group, and reads its own SecureString only when `ApiKeyParameter` is set. Scheduler trust is scoped to its group and account, and its role can invoke only the collector. The M2 consumer role is scoped to the `StreamArn` parameter, its two tables, its DLQ, and its log group. M2 consumes the existing [vehicle record contract](record_schema.md) with the existing partition key rule.

### Shared-account isolation

| Boundary | MBTA rule | Enforced by |
| --- | --- | --- |
| Account | Only the approved account. The repository is public, so the ID stays out of Git and is supplied at deployment time. | Guard: SHA-256 fingerprint, then STS for `mbta-aws` in Sydney. Run it before every deployment, including M2 and M3. |
| Stacks | `theclouders-mbta-artifacts`, `theclouders-mbta-dev`, `theclouders-mbta-m2-dev`, and `theclouders-mbta-m3-monitoring` only | Collector: template condition on stack name and Region. Others: their deployment commands |
| Physical names | Every named resource in all four templates derives from the stack name | Guard: namespace check on the collector. Tests: the same check on the M2, M3, and bootstrap templates |
| IAM | Roles under `/theclouders/mbta/`, scoped to MBTA resources | Guard and tests: IAM path. Tests: collector policy scope |
| Parameters | Parameter Store names under `/theclouders/mbta/` | `ApiKeyParameter` pattern |
| Ownership | Stacks and taggable resources carry `Project=TheCloudersMBTA` and `Environment=dev` | Guard: an existing `theclouders-mbta-dev` stack without both tags blocks deployment |

Account-wide quotas are shared with ThinkAlpha, including Lambda concurrency and Kinesis shard limits. On 5 December 2026 the account's Lambda concurrency quota was 400, so the collector's reserved concurrency of 1 is safe. Activate `Project` as a cost allocation tag to separate MBTA spend in Cost Explorer.

Two older stacks from an earlier bootstrap attempt, `theclouders-bootstrap-identity-dev` and `theclouders-mbta-bootstrap-dev` (`REVIEW_IN_PROGRESS`), are not used by this procedure. Leave them for the account owner to review; do not execute or delete them.

## SAM deployment procedure

The [demo runbook](demo_runbook.md) has the full PowerShell sequence for all three stacks, the end-to-end checks, and how to stop the pipeline. The rules below apply to every step.

### Local build

Run from the repository root with Python 3.12 on `PATH`, SAM CLI installed, and the [local checks](../README.md#local-verification) passing. SAM builds to `.aws-sam/build/`. See the [runbook](runbook.md#configuration-and-review) for the console ZIP.

```powershell
sam build --template-file template.yaml --no-cached
python scripts/render_console_template.py template.console.json
cfn-lint --template template.yaml template.console.json infra/m2_processor.yaml infra/bootstrap.yaml monitoring/monitoring.yaml
```

### Rules for every deployment

1. **Verify the account first.** Read the approved account ID from `aws sts get-caller-identity --profile mbta-aws` and keep it out of Git. Run `python scripts/verify_deployment_account.py --expected-account $MbtaAccount --check-build` before each deployment. The guard accepts the ID only if its SHA-256 fingerprint matches the one pinned in the script and STS for `mbta-aws` in Sydney returns the same account. Changing the fingerprint requires a reviewed commit. The guard also blocks a template that weakens the account, Region, and stack-name condition, names a resource outside the stack namespace, or places an IAM role outside `/theclouders/mbta/`. It stops if a `theclouders-mbta-dev` stack exists without both MBTA tags. `TheCloudersAccountId` has no default; pass the same account ID on every collector deployment, because CloudFormation removes resources when their condition changes to false. [CloudFormation conditions](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/conditions-section-structure.html)
2. **Create change sets, review, then execute.** Use `--no-execute-changeset` (SAM) or `--no-execute-changeset` with `aws cloudformation deploy`, review the resource list, replacements, tags, and parameters, then execute the exact change set. Never delete or import a resource to resolve a conflict.
3. **Deploy in order with the schedule disabled.** Artifacts, then the collector with `ScheduleState=DISABLED`, then M2 with the collector's `StreamArn` output, then monitoring. Enable the schedule only after all three stacks are complete and a manual invocation has passed end to end.
4. **API key.** The deployed collector reads the MBTA key from the existing Standard SecureString `/theclouders/mbta/api-key` (`ApiKeyParameter=/theclouders/mbta/api-key`, 1,000 requests per minute). Its value stays in Parameter Store; only the collector reads it. Without a key, deploy with `ApiKeyParameter=''`: the collector then calls MBTA anonymously (20 requests per minute, enough for one poll a minute) and its role gets no Parameter Store access. A key is created or rotated by an authorized operator through the Parameter Store console, never through command arguments or logs.
5. **Email alerts need a confirmed subscription.** The alarms publish to the SNS topic `theclouders-mbta-m3-monitoring-alerts`, which had no subscriptions on 5 December 2026. The owner of an address subscribes it with `aws sns subscribe` and must click **Confirm subscription** in the email from AWS before any alert email arrives. The exact commands are in the [demo runbook](demo_runbook.md#email-alerts-sns). Never subscribe an address without its owner's consent.

## Operating the deployed pipeline

The [demo runbook](demo_runbook.md) has the exact PowerShell commands. In short:

| Task | Where |
| --- | --- |
| Verify the account and Region before any change | [Account and Region verification](demo_runbook.md#account-and-region-verification) |
| Start or stop the one-minute schedule (`Set-MbtaSchedule ENABLED` or `DISABLED`) | [Start and stop the schedule](demo_runbook.md#6-start-and-stop-the-schedule) |
| Run the dashboard on the AWS data (`SOURCE=dynamodb`) | [Present the dashboard](demo_runbook.md#7-present-the-dashboard) |
| Read the alarms and the CloudWatch dashboard | [Monitoring](demo_runbook.md#4-monitoring) |
| Subscribe an email address to the alerts | [Email alerts (SNS)](demo_runbook.md#email-alerts-sns) |
| Stop the cost and clean up | [Cost and cleanup](demo_runbook.md#9-cost-and-cleanup) |
| What was observed in the first deployment (the 37-record test, the failure test, scheduled runs) | [Deployment record](demo_runbook.md#deployment-record) |

| Member | Owns | Stack |
| --- | --- | --- |
| Member 1 | Collector, artifact bucket, deployment guard, AWS operations | `theclouders-mbta-artifacts`, `theclouders-mbta-dev` |
| Member 2 | Processor, DynamoDB tables, DLQ, replay | `theclouders-mbta-m2-dev` |
| Member 3 | Alarms, CloudWatch dashboard, SNS topic, Streamlit dashboard | `theclouders-mbta-m3-monitoring` |

## Sydney cost estimate

About **US$14.17 per 30-day month** at public Sydney list rates checked on 29 November 2026, before credits, allowances, taxes, and variable KMS API charges. The model assumes one shard, one poll per minute, one 50 KiB page and 30 vehicle records per poll, records within one 25 KB PUT unit, two seconds at 256 MiB per invocation, and 5 KiB of logs per poll. These are planning assumptions. Replace them with measured counts after the authorized smoke test.

| M1 service | Monthly calculation | USD |
| --- | --- | ---: |
| Kinesis shard | 720 hours × $0.0184 | 13.25 |
| Kinesis writes | 1.296 million PUT units × $0.0195 per million | 0.03 |
| S3 raw archive | 43,200 PUTs × $0.0055 per 1,000 and roughly 4.12 GiB at steady state × $0.025 per GiB-month | 0.34 |
| Lambda | 21,600 GB-s × $0.0000166667 and 43,200 × $0.20 per million requests | 0.37 |
| CloudWatch Logs | About 0.206 GiB ingested at $0.67 per GiB and seven days of storage at $0.033 per GiB-month | 0.14 |
| EventBridge Scheduler | 43,200 invocations × $1.20 per million at list rate | 0.05 |
| Standard Parameter Store | One Standard parameter with standard throughput | 0.00 |

The individual rows are rounded. A launched shard alone costs **US$13.25 per 30 days** with the schedule disabled. S3 steady-state storage includes up to roughly 60 days of bytes under the versioned lifecycle. A bootstrap artifact bucket holding 0.1 GiB with ten monthly PUTs adds under US$0.01. AWS-managed keys have no monthly key fee. Add US$0.03 per 10,000 billable symmetric KMS requests, including eligible Kinesis and Parameter Store activity. Retries, replay, extra pages, optional monitoring, and transfers can add charges. Scheduler's published allowance covers 14 million invocations per month when available. [Sydney Kinesis prices](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonKinesis/current/ap-southeast-2/index.json) · [S3](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonS3/current/ap-southeast-2/index.json) · [Lambda](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AWSLambda/current/ap-southeast-2/index.json) · [CloudWatch](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonCloudWatch/current/ap-southeast-2/index.json) · [EventBridge](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AWSEvents/current/ap-southeast-2/index.json) · [Scheduler allowance](https://aws.amazon.com/eventbridge/pricing/) · [KMS](https://aws.amazon.com/kms/pricing/) · [Parameter Store](https://aws.amazon.com/systems-manager/pricing/)

M2 runs in a separate stack. On 5 December 2026 the default routes (Red, Orange, and bus 1) carried 37 to 39 vehicles a minute in Boston's evening. Each record costs one write unit in `history`, one in `latest`, and up to two more in its `RouteIndex` index when the index key changes: up to about 6.6 million write units a month at that rate, or about **US$4.70 per month** at the Sydney on-demand rate used above (about US$0.71 per million). History items expire 7 days after `collected_at` through DynamoDB TTL, so storage stays small. The monitoring stack adds six standard alarms (about US$0.60 per month) and one dashboard, and the collector and processor publish eight custom metrics (up to about US$2.40 per month beyond the free tier). CloudWatch's free tier covers ten alarms, ten custom metrics, and three dashboards per account, but the account is shared, and it already had six other alarms.

**All stacks together, schedule enabled:** about US$0.65 to US$0.80 a day, or US$20 to US$24 a month, most of it the Kinesis shard. With the schedule disabled, the shard keeps costing about US$0.44 a day until the collector stack is deleted. Both exceed a US$10 monthly budget, so stop the schedule after the demo and delete the stacks when the project no longer needs them ([cost and cleanup](demo_runbook.md#9-cost-and-cleanup)). Measure the real numbers in Cost Explorer with the `Project` tag after a day of running. [Sydney DynamoDB prices](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonDynamoDB/current/ap-southeast-2/index.json)
