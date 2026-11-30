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

The checked-in examples are synthetic. The producer regression tests match the normalized fixture and the decoded Kinesis fixture, including its partition key.

- [MBTA response](../sample_data/mbta_vehicles_response.synthetic.json)
- [Normalized record](../sample_data/vehicle_record.synthetic.json)
- [Kinesis event](../sample_data/kinesis_event.synthetic.json)
- [Member 2 handover and replay fixtures](member2_handover.md)

HTTP 200 response bodies within the collector's safety limits are archived byte for byte before JSON parsing. The object key is `raw/vehicle/YYYY/MM/DD/HH/vehicle_HHMMSS_<request-id>_<zero-based-page>.json`. S3 user metadata `collected-at` stores the full timestamp used in the stream record. See the runbook for partial publication and replay. [MBTA V3 Swagger](https://api-v3.mbta.com/docs/swagger/swagger.json) · [JSON:API format](https://jsonapi.org/format/)
