
# MBTA Real-Time Vehicle Data Streaming on AWS

**A Serverless Data Engineering Pipeline for Public Transportation Monitoring**

`Cloud Computing (CO3141)` · `CC01` · `The Clouders` · `December 2026`

A serverless data engineering project that collects live vehicle observations from the MBTA V3 API, processes them through an AWS streaming pipeline, and delivers real-time fleet analytics through a Streamlit dashboard.

The system integrates Amazon Kinesis Data Streams, AWS Lambda, Amazon S3, DynamoDB, and CloudWatch to demonstrate event-driven ingestion, asynchronous processing, fault handling, persistent storage, and operational monitoring.

**Data source:** [MBTA V3 API – Vehicles](https://api-v3.mbta.com/docs/swagger/index.html#/Vehicle/ApiWeb_VehicleController_index)

---

## 1. Project Overview

Public transportation systems generate continuously changing vehicle data. Collecting, processing, and presenting these observations requires a reliable data pipeline that can handle asynchronous processing, data validation, and operational failures.

This project implements a serverless pipeline that:

- Collects paginated vehicle observations from the MBTA V3 API.
- Archives original API responses in Amazon S3.
- Publishes normalized vehicle records to Amazon Kinesis Data Streams.
- Validates and persists records using AWS Lambda and DynamoDB.
- Provides fleet visualization and operational analytics through Streamlit.
- Monitors pipeline health using CloudWatch metrics, alarms, and SNS notifications.

**Primary objective:** Design and deploy a modular, fault-aware streaming architecture that demonstrates how cloud-native services can support near-real-time transportation data applications.

## 2. Technology Stack

| Category | Technologies |
|---|---|
| Programming | Python 3.12 |
| Data source | MBTA V3 REST API, JSON:API |
| Data ingestion | AWS Lambda, EventBridge Scheduler |
| Streaming | Amazon Kinesis Data Streams |
| Raw data storage | Amazon S3 |
| Stream processing | AWS Lambda |
| Database | Amazon DynamoDB |
| Failure handling | Amazon SQS Dead-Letter Queue |
| Monitoring | Amazon CloudWatch, Amazon SNS |
| Visualization | Streamlit |
| Infrastructure | AWS SAM, AWS CloudFormation |
| Quality assurance | unittest, Ruff, cfn-lint, GitHub Actions |

## 3. System Architecture

The architecture separates data collection, streaming, processing, storage, visualization, and monitoring into independent components.

```mermaid
flowchart LR
    API[MBTA V3 API]
    EB[EventBridge Scheduler]
    C[Collector Lambda]

    S3[(Amazon S3<br/>Raw JSON Archive)]
    K[(Kinesis Data Streams)]

    ESM[Lambda Event Source Mapping]
    P[Processor Lambda]

    H[(DynamoDB<br/>History)]
    L[(DynamoDB<br/>Latest)]

    DLQ[(Amazon SQS<br/>Dead-Letter Queue)]

    D[Streamlit Dashboard]

    CW[CloudWatch<br/>Metrics and Alarms]
    SNS[Amazon SNS<br/>Email Notifications]

    EB --> C
    API --> C

    C -->|Raw API pages| S3
    C -->|Normalized records| K

    K --> ESM
    ESM --> P

    P --> H
    P --> L
    P -->|Failed records| DLQ

    L --> D
    API -.->|Direct API mode| D

    C -.-> CW
    P -.-> CW
    K -.-> CW
    DLQ -.-> CW

    CW --> SNS
```

**Architecture note:** S3 and Kinesis are separate Collector outputs. The Collector archives each raw API page before publishing its normalized records. The Processor consumes Kinesis directly; S3 is retained for inspection and recovery through raw-data replay.

### Data Flow

1. **Data Collection:** EventBridge Scheduler invokes the Collector Lambda every minute when enabled. The Collector retrieves paginated vehicle observations from the MBTA API, including route, trip, and stop relationships.

2. **Raw Archival and Streaming:** Original API responses are stored in S3, while normalized vehicle records are published to Kinesis Data Streams.

3. **Stream Processing:** The Processor Lambda consumes Kinesis records in batches, validates their structure, normalizes timestamps, and prepares them for database persistence.

4. **Data Persistence:** Valid observations are written to two DynamoDB tables: `History` for historical snapshots and `Latest` for the most recent accepted state of each vehicle.

5. **Visualization and Monitoring:** Streamlit presents vehicle locations, fleet indicators, and operational events. CloudWatch tracks pipeline metrics and alarms, with SNS providing an optional notification channel.

## 4. Key Engineering Design

The project addresses several important data engineering challenges beyond basic API integration.

| Engineering area | Implementation |
|---|---|
| Data ingestion | Paginated API requests, bounded retries, timeout controls, and pagination-loop protection |
| Data durability | Original JSON responses archived in S3 with 30-day retention |
| Stream processing | Kinesis-based asynchronous consumption with batch processing |
| Data validation | Strict Base64, UTF-8, JSON, and record-schema validation |
| Idempotency | Conditional DynamoDB writes prevent duplicate historical snapshots |
| Data consistency | Timestamp-based conditional updates prevent older observations from overwriting newer states |
| Fault tolerance | Partial batch failure reporting, batch bisection, retry limits, and SQS DLQ |
| Data recovery | S3 raw-data replay utility with dry-run support |
| Observability | Custom application metrics, CloudWatch dashboard, six alarms, and optional SNS notifications |

### Storage Model

**DynamoDB History**

- Stores historical vehicle observations.
- Uses `vehicle_id` and `collected_at` as the composite key.
- Supports configurable expiration, with a default seven-day retention period.

**DynamoDB Latest**

- Maintains one accepted state per vehicle.
- Uses `vehicle_id` as its partition key.
- Provides a `RouteIndex` global secondary index for route-based access patterns.

### Delivery and Failure Handling

The streaming pipeline uses at-least-once delivery semantics rather than claiming exactly-once processing.

Conditional writes provide item-level idempotency, while the SQS Dead-Letter Queue captures records that continue to fail after the configured processing attempts.

The raw S3 archive also provides a recovery source when stream publication or downstream processing requires investigation or replay.

## 5. Dashboard and Analytics

The Streamlit dashboard supports two data-source modes:

| Mode | Description |
|---|---|
| `SOURCE=mbta` | Retrieves vehicle observations directly from the MBTA API (default). |
| `SOURCE=dynamodb` | Reads persisted vehicle states from the DynamoDB Latest table. |

The dashboard provides:

- Vehicle locations and movement visualization.
- Route-level fleet summaries.
- Vehicle event timelines and movement trails.
- Bunching and spacing indicators.
- Occupancy and vehicle freshness indicators.
- Estimated speed and slow-zone analysis.

The analytical indicators are project-defined estimates based on available vehicle observations, not official MBTA service-performance measurements.

## 6. Testing and Deployment Evidence

The project includes automated tests covering the Collector, Processor, dashboard, infrastructure configuration, and deployment guard.

### Recorded End-to-End Acceptance Test

The deployment runbook documents a manual acceptance run on **5 December 2026**.

| Pipeline stage | Observed records |
|---|---:|
| Collector publication | 37 |
| Kinesis incoming records | 37 |
| Processor received / inserted | 37 / 37 |
| DynamoDB History | 37 |
| DynamoDB Latest | 37 |
| Dashboard | 37 vehicles |

A subsequent observation covering nine scheduled invocations recorded:

- 336 records published to Kinesis.
- 336 records received and inserted by the Processor.
- Zero invalid, failed, or duplicate records.
- 373 historical items and 38 latest-state vehicle items at the end of the observation.

### Controlled Failure Test

A controlled invalid-record test verified the failure-handling mechanism:

1. A malformed Kinesis record was rejected by the Processor.
2. Processing failed across three recorded attempts.
3. The failure was routed to the SQS Dead-Letter Queue.
4. The corresponding CloudWatch alarms entered the ALARM state.
5. CloudWatch successfully invoked the configured SNS topic actions.

A separate authorized SNS email-delivery test on **8 December 2026** confirmed that the notification reached an email endpoint.

These observations demonstrate documented functional and failure-handling behavior. They are not presented as production-scale load testing or a service availability benchmark.

## 7. Local Setup

### Requirements

- Python 3.12
- Git
- Internet access for the MBTA API

### Run the Dashboard

Clone the repository and install the dashboard dependencies:

```bash
git clone <repository-url>
cd <repository-directory>

python -m pip install -r dashboard/requirements.txt

streamlit run dashboard/app.py
```

The default configuration uses the MBTA API directly and does not require an AWS account.

To use persisted AWS pipeline data, configure `SOURCE=dynamodb` and the required AWS access settings. See [Dashboard Documentation](dashboard/README.md).

### Run Local Verification

Install development and dashboard dependencies:

```bash
python -m pip install -r requirements-dev.txt -r dashboard/requirements.txt
```

Run the automated test suite:

```bash
python -m unittest discover -s tests -v
```

Run code quality checks:

```bash
python -m ruff check --select E4,E7,E9,F,I --target-version py312 producer processor tests scripts capture_vehicle.py

python -m ruff format --check --target-version py312 producer processor tests scripts capture_vehicle.py
```

Validate infrastructure templates:

```bash
python scripts/render_console_template.py template.console.json

cfn-lint --template template.yaml template.console.json infra/m2_processor.yaml infra/bootstrap.yaml monitoring/monitoring.yaml
```

Tests use synthetic fixtures, mocked AWS clients, and in-memory HTTP responses to support repeatable local verification.

GitHub Actions is configured to run the project checks on pushes to `m1-collector` and on pull requests.

## 8. Deployment and Operations

The AWS infrastructure is deployed in **Asia Pacific (Sydney) – `ap-southeast-2`**.

Infrastructure provisioning uses AWS SAM and CloudFormation across the artifacts, Collector, Processor, and monitoring stacks.

The deployment workflow includes:

- Account and deployment guards.
- Reviewed CloudFormation change sets.
- Explicit control of the scheduled Collector.
- Operational verification through AWS Console and CloudWatch.

The Collector schedule is disabled by default and must be explicitly enabled.

See the [Deployment Runbook](docs/demo_runbook.md) for the complete deployment, verification, demonstration, and shutdown procedure.

## 9. Repository Structure

```text
.
├── producer/              # MBTA collection and Kinesis publishing
├── processor/             # Stream processing and DynamoDB persistence
├── dashboard/             # Streamlit dashboard and analytics
├── infra/                 # Processor and bootstrap infrastructure
├── monitoring/            # CloudWatch dashboard, alarms, and SNS
├── tests/                 # Automated tests and infrastructure contracts
├── scripts/               # Deployment and validation utilities
├── docs/                  # Technical and operational documentation
├── template.yaml          # Collector infrastructure (AWS SAM)
└── README.md
```

## 10. Current Limitations and Future Work

The current implementation establishes a functional serverless streaming pipeline, but several improvements remain:

- **Scalability:** Evaluate Kinesis capacity through representative load testing.
- **Database efficiency:** Replace the dashboard's DynamoDB Scan-based access pattern with a more efficient query-oriented approach.
- **Data quality:** Strengthen future-timestamp validation and route-based grouping using consistent identifiers.
- **CI coverage:** Extend linting and formatting checks to dashboard source files.
- **Monitoring:** Conduct additional controlled tests for end-user notification delivery and operational failure scenarios.

These improvements will help establish stronger evidence for scalability, data quality, and operational reliability.

## 11. Technical Documentation

| Document | Description |
|---|---|
| [Record Schema](docs/record_schema.md) | Vehicle record structure and data contract |
| [Collector Runbook](docs/runbook.md) | Collection configuration, retries, and raw-data recovery |
| [Processor Documentation](processor/README.md) | Processing modules, packaging, and replay |
| [Dashboard Documentation](dashboard/README.md) | Dashboard configuration and data sources |
| [Monitoring Documentation](monitoring/README.md) | CloudWatch metrics, alarms, and deployment |
| [Deployment Guide](docs/deployment.md) | AWS deployment architecture and configuration |
| [Demo Runbook](docs/demo_runbook.md) | Deployment, end-to-end verification, and shutdown |
| [Cost Cleanup Plan](docs/cost_cleanup_plan.md) | AWS resource cleanup and cost management |

## 12. Team – The Clouders

| Member | Engineering Contribution |
|---|---|
| **Le Hien Vinh** | System Architecture, MBTA Data Collection, S3 Archival, and Kinesis Publishing |
| **Ton That Gia Huy** | Stream Processing, Record Validation, DynamoDB Persistence, and Raw-Data Replay |
| **Dang Thanh Phu** | Dashboard Development, Real-Time Analytics, and CloudWatch Monitoring |

---

**Project Status:** Deployed with documented end-to-end acceptance observations and controlled failure-handling verification.

**Scope:** Academic engineering project. The recorded results demonstrate functional integration and bounded operational behavior; production-scale capacity and availability have not been established.
