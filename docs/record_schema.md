# Record contract v1 (proposed; M2/M3 approval required)
One JSON object per Kinesis record, UTF-8. Envelope: dataset, collected_at,
source_updated_at, payload. Vehicle payload id is a string; collected_at is UTC
ISO-8601 (millisecond precision), per API page request start; source_updated_at
is the original timestamp or null. Missing values stay null.
Vehicle fields: id, label, route_id, trip_id, stop_id, latitude, longitude,
bearing, speed (m/s), direction_id, current_status, current_stop_sequence,
occupancy_status, revenue_status, carriages.
Optional additions proposed: route_name, trip_headsign, stop_name, derived from
included by (type,id). M2 must tolerate nullable fields and extra attributes.
Partition key: route_id, fallback vehicle id. PutRecords does not guarantee
strict ordering; delivery is at-least-once, not exactly-once. M2 should use
idempotent writes keyed by vehicle id and normalized observation timestamp
(e.g. collected_at for snapshot history); decide separately how to deduplicate
unchanged source timestamps. Dashboard counts unique vehicle ids, not rows.
Raw S3 key: raw/vehicle/YYYY/MM/DD/HH/vehicle_HHMMSS_<request-id>_<page>.json.
Original response bytes per successful HTTP request are retained before parsing.
Unique names avoid normal collisions; S3 Object Lock is not configured.
The sample_data files are synthetic fixtures, not captured live observations.
