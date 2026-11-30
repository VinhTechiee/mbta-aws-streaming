# Member 2 handover

M1 publishes one UTF-8 JSON observation per Kinesis record. See the [v1 wire contract](record_schema.md) for the exact fields and the [live MBTA measurements](mbta_live_capture.md) for observed nulls, enrichment, and sizes. The integration can be tested locally now. M1 will supply the actual `StreamArn` output once deployment in the dedicated TheClouders account is approved and complete. The planned Sydney stream has one provisioned shard and 24 hours of retention.

## Consumer contract

1. Read each item in the Lambda event's `Records` list. Strictly decode Base64 from `record.kinesis.data`, then decode UTF-8 and parse JSON. Validate the `vehicle` dataset, nonempty `payload.id`, and offset-aware `collected_at`. Accept additional properties and nullable payload fields, including `source_updated_at`. Preserve nulls in storage or omit them consistently. Convert numeric coordinates to DynamoDB-compatible numbers without rounding to integers.
2. Use `(payload.id, collected_at)` as the history key, with a conditional write or equivalent idempotent update. The partition key is `route_id` when available and the vehicle ID otherwise. An identical delivery produces one history row. A later poll reporting the same source instant produces another history row because it has a new `collected_at`.
3. For the latest-state projection, compare parsed UTC instants. Use a valid `source_updated_at` or fall back to `collected_at`. Use `collected_at` as the tiebreaker for equal source instants and condition the DynamoDB update on this ordering. Kinesis arrival order and local-time strings cannot determine freshness. On retry, complete or confirm both history and latest-state work before acknowledging the record.
4. If the event source mapping uses `ReportBatchItemFailures`, return the failed Kinesis `sequenceNumber` as `itemIdentifier`. Lambda can replay the suffix beginning at the lowest failed sequence. Set a bounded retry and failure-destination policy for malformed records before enabling the mapping. Never count retries as additional vehicles. [Lambda partial batch response](https://docs.aws.amazon.com/lambda/latest/dg/services-kinesis-batchfailurereporting.html) · [Kinesis duplicate handling](https://docs.aws.amazon.com/streams/latest/dev/kinesis-record-processor-duplicates.html)

## Integration fixtures

Use the [single-record Kinesis fixture](../sample_data/kinesis_event.synthetic.json) for the basic decode and partition-key check. The [synthetic Kinesis batch](../sample_data/member2_batch.synthetic.json) exercises retries, out-of-order observations, and nullable data. Its [expected history keys, latest projections, and partial response](../sample_data/member2_batch_expected.synthetic.json) are provided for M2 tests.

| Sequence | Record | Expected effect |
| --- | --- | --- |
| `201` | Fresh observation for vehicle 001 with a carriage array and populated occupancy | Insert history and latest state. |
| `202` | Exact repeat of 201 with a new stream sequence | Keep one history row and the same latest state. |
| `203` | Later collection of an older source instant, represented in UTC | Insert history and preserve the newer latest state. |
| `204` | Vehicle 002 with null route and source timestamp, nullable payload fields, and an empty carriage array | Use the vehicle ID as partition key and the collection instant for freshness. |
| `205` | Base64 decodes to invalid JSON | Report sequence 205 under partial batch failure handling. |
| `206` | Later collection of the same source instant as 201 | Insert history and update the latest-state tiebreaker when processed. Replay is idempotent. |

After an approved deployment, confirm the `StreamArn` against the collector stack and its `Project=TheClouders` and `Workload=MBTA` tags. Keep the consumer role scoped to that stream and the Member 2 storage resources. An approved smoke test should verify the archived page, M1 publication counts, M2 history and latest state, and handling of a duplicate before the schedule is enabled. [Deployment review](deployment.md#review-and-execution-after-approval)
