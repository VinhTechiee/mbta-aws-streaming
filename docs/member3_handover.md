# Member 3 handover — DynamoDB schema and dashboard queries

Member 2 consumes the Member 1 Kinesis vehicle stream (`theclouders-mbta-dev-vehicles`) and writes validated, UTC-normalized vehicle observations into two DynamoDB tables in `ap-southeast-2` (stack `theclouders-mbta-m2-dev`, template [infra/m2_processor.yaml](../infra/m2_processor.yaml)).

## Tables owned by Member 2

### 1. History table: `theclouders-mbta-m2-dev-history`
Stores one immutable snapshot per `(vehicle_id, collected_at)` poll. Duplicate Kinesis deliveries with the same `(vehicle_id, collected_at)` are ignored via conditional `PutItem`.

| Attribute | Type | Key / Role | Notes |
| --- | --- | --- | --- |
| `vehicle_id` | `S` | Partition key (`HASH`) | `payload.id` |
| `collected_at` | `S` | Sort key (`RANGE`) | UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SS.mmmZ`) |
| `partition_key` | `S` | Attribute | `payload.route_id` when present, otherwise `payload.id` |
| `dataset` | `S` | Attribute | Always `"vehicle"` |
| `source_updated_at` | `S` or `NULL` | Attribute | Original MBTA `attributes.updated_at` string or `null` |
| `effective_updated_at` | `S` | Attribute | UTC `source_updated_at` (fallback `collected_at`), `YYYY-MM-DDTHH:MM:SS.ffffffZ` |
| `payload` | `M` | Attribute | Full vehicle payload (`latitude`, `longitude`, `bearing`, `speed`, `current_status`, `route_id`, `route_name`, `trip_headsign`, `stop_name`, `carriages`, ...) |
| `expires_at` | `N` | TTL attribute | Epoch seconds, `HistoryRetentionDays` (default 7) after `collected_at`. DynamoDB deletes the item some time after this, usually within a few days, so filter on `collected_at` rather than relying on exact expiry. Absent when retention is 0. |

### 2. Latest-state table: `theclouders-mbta-m2-dev-latest`
Stores one current row per vehicle. Older/out-of-order observations cannot overwrite newer ones (ordered by UTC `effective_updated_at`, with `collected_at_sort` as tiebreaker).

| Attribute | Type | Key / Index | Notes |
| --- | --- | --- | --- |
| `vehicle_id` | `S` | Partition key (`HASH`) | `payload.id` |
| `route_id` | `S` | GSI `RouteIndex` (`HASH`) | Omitted when `payload.route_id` is `null` (sparse index) |
| `effective_updated_at` | `S` | GSI `RouteIndex` (`RANGE`) | UTC `YYYY-MM-DDTHH:MM:SS.ffffffZ` |
| `collected_at` | `S` | Attribute | UTC `YYYY-MM-DDTHH:MM:SS.mmmZ` |
| `collected_at_sort` | `S` | Attribute | UTC `YYYY-MM-DDTHH:MM:SS.ffffffZ` |
| `source_updated_at` | `S` or `NULL` | Attribute | Original MBTA timestamp or `null` |
| `partition_key` | `S` | Attribute | `payload.route_id` when present, otherwise `payload.id` |
| `dataset` | `S` | Attribute | Always `"vehicle"` |
| `payload` | `M` | Attribute | Latest vehicle payload |

**GSI `RouteIndex`:** `HASH = route_id`, `RANGE = effective_updated_at`, `ProjectionType = ALL`.

## Recommended queries for Member 3

1. **All active vehicles / map markers / counts by route:**
   - `Scan` `theclouders-mbta-m2-dev-latest` (optionally with `FilterExpression = "effective_updated_at >= :cutoff"`, where `:cutoff` is a UTC string `YYYY-MM-DDTHH:MM:SS.ffffffZ`, e.g., 10 minutes ago).
   - Because `vehicle_id` is the primary key of `latest`, counting items directly gives unique vehicle counts without extra deduplication.
2. **Vehicles on a specific route (`Red`, `Orange`, `1`, ...):**
   - `Query` `theclouders-mbta-m2-dev-latest` on `IndexName="RouteIndex"` with `KeyConditionExpression = "route_id = :route_id AND effective_updated_at >= :cutoff"`.
3. **Single vehicle details:**
   - `GetItem` on `theclouders-mbta-m2-dev-latest` with `Key={"vehicle_id": vehicle_id}`.
4. **Recent vehicle trajectory / snapshot history:**
   - `Query` `theclouders-mbta-m2-dev-history` with `KeyConditionExpression = "vehicle_id = :vid AND collected_at BETWEEN :start_utc AND :end_utc"` (`...Z` millisecond UTC strings).

## Important implementation notes for Member 3

- **DynamoDB `Decimal` numbers:** Numeric fields inside `payload` (`latitude`, `longitude`, `bearing`, `speed`, `direction_id`, `current_stop_sequence`) are stored without rounding and returned by `boto3` as `decimal.Decimal`. Convert `Decimal` to `float` or `int` before charting them or serializing them to JSON.
- **Sparse `RouteIndex`:** Vehicles whose `payload.route_id` is `null` do not have a top-level `route_id` attribute in `latest`, so they appear in base-table `Scan`/`GetItem` but are skipped by `RouteIndex`.
- **Nullable payload fields:** Fields such as `speed`, `bearing`, `occupancy_status`, `stop_id`, `stop_name`, `trip_id`, `trip_headsign`, `carriages` may be `null` (or `[]` for `carriages`).
- **IAM read permissions for the dashboard role:**
  - `dynamodb:GetItem`, `dynamodb:Query`, `dynamodb:Scan` on:
    - `arn:aws:dynamodb:ap-southeast-2:<account-id>:table/theclouders-mbta-m2-dev-history`
    - `arn:aws:dynamodb:ap-southeast-2:<account-id>:table/theclouders-mbta-m2-dev-latest`
    - `arn:aws:dynamodb:ap-southeast-2:<account-id>:table/theclouders-mbta-m2-dev-latest/index/RouteIndex`

## Example `latest` item

```json
{
  "vehicle_id": "demo-vehicle-001",
  "route_id": "Red",
  "collected_at": "2026-11-29T14:04:00.000Z",
  "collected_at_sort": "2026-11-29T14:04:00.000000Z",
  "effective_updated_at": "2026-11-29T14:01:55.000000Z",
  "source_updated_at": "2026-11-29T09:01:55-05:00",
  "partition_key": "Red",
  "dataset": "vehicle",
  "payload": {
    "id": "demo-vehicle-001",
    "label": "DEMO",
    "latitude": 42.36,
    "longitude": -71.06,
    "bearing": null,
    "speed": null,
    "direction_id": null,
    "current_status": "IN_TRANSIT_TO",
    "current_stop_sequence": null,
    "occupancy_status": "MANY_SEATS_AVAILABLE",
    "revenue_status": "REVENUE",
    "carriages": [
      {
        "label": "DEMO-A",
        "occupancy_status": null,
        "occupancy_percentage": null
      }
    ],
    "route_id": "Red",
    "trip_id": "demo-trip",
    "stop_id": null,
    "route_name": "Red Line",
    "trip_headsign": "Demo destination",
    "stop_name": null
  }
}
```

## Integration checklist

1. Member 1 deploys `theclouders-mbta-dev` (`ScheduleState=DISABLED`) and shares `StreamArn`.
2. Member 2 deploys `theclouders-mbta-m2-dev` ([infra/m2_processor.yaml](../infra/m2_processor.yaml)) and shares `HistoryTableName` and `LatestTableName`.
3. Run one manual collector invocation; confirm rows appear in `history` and `latest` before enabling the 1-minute schedule and connecting the dashboard.
