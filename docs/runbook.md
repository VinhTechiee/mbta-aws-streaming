# Member 1 collector runbook

## Configuration and review

`template.yaml` is the source for both deployment paths. SAM packages `producer/`. See [the Sydney deployment procedure](deployment.md) for account checks, isolation, and deployment gates. For a future console deployment, render the plain CloudFormation template and create the Lambda ZIP locally.

```sh
python scripts/render_console_template.py template.console.json
cd producer
python -m zipfile -c ../collector.zip handler.py
cd ..
python -m zipfile -l collector.zip
```

The ZIP should contain `handler.py` at its root. The console template uses `CollectorCodeBucket` and `CollectorCodeKey` for an existing S3 artifact in the stack Region. Use a unique object key for each build so CloudFormation detects code changes. Both paths create named roles and require `CAPABILITY_NAMED_IAM`. Use the dedicated `theclouders-mbta-dev` stack name in Sydney. CloudFormation can replace resources when names change, including the raw bucket and stream. For a future update, disable the schedule before a replacement, review the change set, and coordinate any stream ARN change with M2. Allow up to 15 minutes for S3 versioning to propagate before enabling the collector. [Scheduler schedule properties](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-scheduler-schedule.html) · [S3 versioning propagation](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-properties-s3-bucket-versioningconfiguration.html)

- `ApiKeyParameter` is the path of a Systems Manager Parameter Store `SecureString` in the same account and Region, with default `/theclouders/mbta/api-key`. Overrides stay under `/theclouders/mbta/`. The MVP assumes the default AWS-managed `aws/ssm` key. With this key, parameter retrieval permissions are the main access boundary. The collector reads the parameter each invocation, so rotation takes effect on the next poll. A customer-managed key requires a separately reviewed `kms:Decrypt` permission and key policy. [Parameter Store decryption permissions](https://docs.aws.amazon.com/systems-manager/latest/userguide/ps-restrict-decryption.html)
- `RouteIds` defaults to `Red,Orange,1`. Change it as a comma-separated list of nonempty route IDs. The collector only requests `/vehicles`.
- `ScheduleState` defaults to `DISABLED`. The one-minute schedule targets the unqualified collector and the function has reserved concurrency of one. Scheduler target delivery and Lambda asynchronous execution each set zero configured retries and a 60-second event age. Lambda can still redeliver an asynchronous event, including after throttling or system errors within the event-age window. [Lambda asynchronous error handling](https://docs.aws.amazon.com/lambda/latest/dg/invocation-async-error-handling.html) · [Scheduler retry configuration](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-properties-scheduler-schedule-retrypolicy.html)
- The collector role can write the vehicle archive prefix, publish to the one stream, read the one parameter, and write to the collector log streams. Scheduler trust is scoped to the stack's schedule group and account. Member 2 needs an independent consumer role and the `StreamArn` stack output. [Scheduler role trust](https://docs.aws.amazon.com/scheduler/latest/UserGuide/cross-service-confused-deputy-prevention.html)
- The stream has one provisioned shard, 24-hour retention, and AWS-managed Kinesis encryption. The collector log group keeps seven days. The private S3 bucket uses SSE-S3, TLS enforcement, and versioning. Under `raw/`, current objects expire after 30 days and noncurrent versions expire after 30 days as noncurrent. A normal expiry can leave the underlying bytes as a noncurrent version for another 30 days. The retained bucket and versions continue to incur storage charges after stack deletion, and the provisioned shard incurs charges while it exists, including when the schedule is disabled. Stack deletion removes the stream and its replay window. [S3 lifecycle rules](https://docs.aws.amazon.com/AmazonS3/latest/userguide/intro-lifecycle-rules.html) · [S3 pricing](https://aws.amazon.com/s3/pricing/) · [Kinesis pricing](https://aws.amazon.com/kinesis/data-streams/pricing/)

## Failure handling

| Stage | Behavior and operator action |
| --- | --- |
| `configuration` or `ssm` | A missing setting, invalid route list, or failed key read stops the poll. Check the environment configuration, the exact parameter path and type, the Region, and the role's access. Treat the Parameter Store value as a secret during diagnosis. |
| `fetch` | The collector sends the key only in the HTTPS `x-api-key` header and declines redirects. It allows up to three HTTP attempts for network and incomplete-read errors or HTTP 429, 500, 502, 503, and 504. It uses jitter and honors `Retry-After` (seconds or HTTP date) and, for 429, MBTA's reset time. An advertised wait over five seconds ends the poll when a retry would otherwise be attempted. Inspect `api_retry` and `api_success`, including the numeric quota header when present. Persistent 401/403 calls for checking the key and persistent 429 calls for checking shared MBTA usage and polling cadence. Incomplete, oversized, or credential-echoing bodies that fail the fetch safeguards never reach the archive. |
| `archive` | S3 must acknowledge the raw page before any of its entries are sent to Kinesis. A timeout can leave an object in S3 with no `raw_saved` event. Check the object key in `collection_failed`, bucket permissions, and remaining time. |
| `normalize` | A fully fetched page is archived before parsing. Malformed JSON:API resources reject the page. Inspect the private archive and compare against the contract. An empty `data` array is a successful page with zero records. |
| `publish` | The collector prepares every entry for the page, then sends batches of up to 40. Acknowledged entries are omitted from retries. Only explicit per-entry throttling or internal failures are retried, up to four calls for a batch. A failed or ambiguous whole request, inconsistent response, or exhausted retry budget ends the poll. Some records on the current page and all acknowledged earlier pages can already be in the stream. Check `PutRecords.FailedRecords`, `PutRecords.ThrottledRecords`, and M2's iterator age. A hot `route_id` maps to one shard even if the stream is resharded. |
| `pagination` | JSON:API next links accept absolute, relative, and `href` forms on the HTTPS MBTA vehicle endpoint. The collector strips `api_key`, maintains the route filter, inclusion list and page size, and rejects conflicting scope or loops. A malformed next link or a next link after 20 pages fails the invocation after the completed pages. MBTA offset pages can change during a poll, so the result can contain omissions or repeated vehicle IDs. |

The function timeout is 55 seconds. AWS clients use standard retry mode with 2 seconds to connect and 3 seconds for read inactivity. SSM and S3 use at most two SDK attempts. Kinesis uses one SDK attempt per application call to avoid automatically resending a batch after an ambiguous response. The producer checks the remaining time before fetch, SSM, S3, each Kinesis attempt, and backoff sleeps. Each HTTP attempt reserves time for archiving and uses a four-second socket timeout, an eight-second response window checked between reads, and a 4 MiB body cap. These are admission and I/O safeguards. DNS, TLS, and blocking socket or SDK calls can still run until Lambda enforces its timeout. [Botocore configuration](https://botocore.amazonaws.com/v1/documentation/api/latest/reference/config.html)

## Monitoring and incident response

Consider the Scheduler delivery and Lambda execution metrics together. Check Scheduler `TargetErrorCount` and `InvocationDroppedCount`, then Lambda `Errors`, `Throttles`, `Duration`, and `AsyncEventsDropped`. In `/aws/lambda/<stack-name>-collector`, use `run_id`, page number, and raw key to correlate `raw_saved`, `page_complete`, and `collection_failed`. `records_on_completed_pages` excludes writes that may have succeeded on the failing page. Check `collection_complete` for full-poll page and record counts. Service errors include a safe stage and summary. Request URLs, headers, response bodies, credentials, and AWS exception details are excluded from collector logs. [Scheduler CloudWatch metrics](https://docs.aws.amazon.com/scheduler/latest/UserGuide/monitoring-cloudwatch.html) · [Kinesis CloudWatch metrics](https://docs.aws.amazon.com/streams/latest/dev/monitoring-with-cloudwatch.html)

```sql
fields @timestamp, @requestId, @message
| filter @message like /collection_failed|kinesis_partial_failure/
| sort @timestamp desc
| limit 50
```

For repeated failures, set the schedule to `DISABLED`, record the last `collection_complete` and affected raw keys, and identify the failing stage. After the cause is fixed, verify one authorized manual invocation and confirm M2 processes the records before restoring `ENABLED`. An invocation samples current MBTA state. Any historical poll that failed before archival may be unrecoverable.

## Replay from the archive

1. Identify affected pages by raw key and request ID. Confirm the desired time range with M2. Use the stream's 24-hour window first when the records were written and remain available.
2. For S3 replay, retrieve a selected raw object and its `collected-at` metadata using a separate, authorized operator identity. Preserve that exact timestamp when running `normalize` from `producer/handler.py`. Objects written by the earlier collector lack this metadata. Their keys preserve seconds only, so exact reconstruction requires an independent copy of the original timestamp. Using a new timestamp creates different observation keys.
3. Review the normalized records with M2 and use an approved write path with the same partition-key rule. Inspect `PutRecords` results on replay too. Logs and archive metadata contain no per-record publication ledger. Replaying a whole page can duplicate observations that reached Kinesis earlier. M2's idempotent writes and latest-state timestamp checks apply to replay traffic.

The MVP has no automatic replay worker, dead-letter queue, or cross-service transaction. A failed poll can leave gaps, duplicate observations, or a partially published page. S3 stores bytes that were successfully fetched and archived. It cannot recover pages that the collector never fetched. [Kinesis duplicate handling](https://docs.aws.amazon.com/streams/latest/dev/kinesis-record-processor-duplicates.html)
