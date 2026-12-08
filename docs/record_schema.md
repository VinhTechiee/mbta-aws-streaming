# Vehicle record contract v1

This is the existing proposed contract for M2/M3 review. The collector emits one UTF-8 JSON object per Kinesis record.

| Envelope field | Meaning |
| --- | --- |
| `dataset` | Always `vehicle` |
| `collected_at` | UTC ISO 8601 with milliseconds and `Z`, captured before the first HTTP attempt for the page |
| `source_updated_at` | MBTA `attributes.updated_at` as supplied, including its original offset, or `null` |
| `payload` | Vehicle observation with the fields below |

| Payload fields | Source and nullability |
| --- | --- |
| `id` | Required, nonempty MBTA vehicle resource ID string |
| `label`, `latitude`, `longitude`, `bearing`, `speed`, `direction_id`, `current_status`, `current_stop_sequence`, `occupancy_status`, `carriages` | MBTA vehicle attributes copied as supplied. Missing values become `null`. Speed is in meters per second. |
| `revenue_status` | MBTA `attributes.revenue_status` when present, including explicit `null`. If absent, use `attributes.revenue`. If both are absent, emit `null`. |
| `route_id`, `trip_id`, `stop_id` | To-one JSON:API relationship IDs. Missing or null linkage becomes `null`. |
| `route_name`, `trip_headsign`, `stop_name` | Existing proposed enrichment fields. The collector joins page-local `included` resources by `(type, id)` and reads `route.attributes.long_name`, `trip.attributes.headsign`, and `stop.attributes.name`. Missing enrichment becomes `null` while the relationship ID is preserved. |

The Kinesis partition key is `payload.route_id` when present and `payload.id` otherwise. The key groups records onto a shard. `PutRecords` retries can change arrival order, and Kinesis consumers can see duplicates. M2 should tolerate nullable fields and extra attributes, and use an idempotent key such as `(payload.id, collected_at)` for snapshot history. A repeated poll can produce a new `collected_at` for the same source observation. Treating unchanged `source_updated_at` values as the same observation is a separate consumer decision. A latest-state projection should guard against older observations overwriting newer ones. Dashboard vehicle counts should use unique vehicle IDs. [Kinesis PutRecords](https://docs.aws.amazon.com/kinesis/latest/APIReference/API_PutRecords.html) · [Kinesis duplicate handling](https://docs.aws.amazon.com/streams/latest/dev/kinesis-record-processor-duplicates.html)

## What the processor stores

**Event time and ingestion time.** `source_updated_at` is the event time: when MBTA says the vehicle reported. `collected_at` is the ingestion time: when the collector captured the page. The processor stores both unchanged and adds `effective_updated_at`, which decides which observation is newest in `latest`. It is `source_updated_at`, or `collected_at` when the source time is missing, unreadable, or more than 5 minutes ahead of `collected_at`. No processing time is stored.

**Bad values.** A record is rejected only when it cannot be decoded or identified: invalid Base64, UTF-8, or JSON, wrong `dataset`, no offset-aware `collected_at`, no `payload` object or `payload.id`, a `route_id` that is not a string, or a non-finite number in a field not listed below. After its retries, its shard and sequence number go to the dead-letter queue. A listed optional field of the wrong type or out of range is stored as `null` and the rest of the observation is kept:

| Fields | Accepted |
| --- | --- |
| `latitude`, `longitude` | Numbers within -90 to 90 and -180 to 180 |
| `speed`, `bearing` | Numbers from 0 to 1000 and 0 to 360 |
| `direction_id`, `current_stop_sequence` | Whole numbers, 0 or 1, and 0 to 1,000,000 |
| `label`, `current_status`, `occupancy_status`, `revenue_status`, `trip_id`, `stop_id`, `route_name`, `trip_headsign`, `stop_name` | Strings |

The processor logs `record_fields_nulled` with the field names, and counts such records in `batch_complete`. The raw page in S3 keeps the original values. Extra fields are stored as supplied.

## Fixtures

The checked-in examples are synthetic. The producer regression tests match the normalized fixture and the decoded Kinesis fixture, including its partition key.

- [MBTA response](../sample_data/mbta_vehicles_response.synthetic.json)
- [Normalized record](../sample_data/vehicle_record.synthetic.json)
- [Kinesis event](../sample_data/kinesis_event.synthetic.json)
- [Member 2 handover and replay fixtures](member2_handover.md)

HTTP 200 response bodies within the collector's safety limits are archived byte for byte before JSON parsing. The object key is `raw/vehicle/YYYY/MM/DD/HH/vehicle_HHMMSS_<request-id>_<zero-based-page>.json`. S3 user metadata `collected-at` stores the full timestamp used in the stream record. See the runbook for partial publication and replay. [MBTA V3 Swagger](https://api-v3.mbta.com/docs/swagger/swagger.json) · [JSON:API format](https://jsonapi.org/format/)
