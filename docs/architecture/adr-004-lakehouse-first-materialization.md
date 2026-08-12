# ADR-004: Lakehouse-First Materialization

- **Status:** Accepted and implemented; production enablement is deployment-owned
- **Date:** 2026-08-11
- **Updated:** 2026-08-11

## Context

Chitral's current product generates related tables and disk-backed Parquet
artifacts. Streaming scheduling and Kafka delivery are useful in other contexts,
but the immediate need is relationship- and time-consistent tables for
Lakehouse pipelines and analytics.

## Decision

The logical synthesis result remains a table bundle. Downloadable Parquet is
the reference output; one selected Lakehouse format/destination will be
added through a typed stage/validate/publish/abort adapter. Kafka is a future
projection of accepted fact/event rows and is not part of this program.

Apache Iceberg is the table format, Amazon S3 is the object store, and the
Iceberg REST catalog is the selected architecture as of 2026-08-11. Production
authentication uses REST SigV4 plus the standard AWS workload-identity
credential provider chain. Static AWS credentials are not part of a generation
specification or registered destination. The catalog client remains injected
behind a narrow boundary so the application can test commit ambiguity and
catalog failures without exposing vendor SDK types to the synthesis engine.

Output adapters receive an immutable plan and bounded batches. They stage data
under job-scoped opaque identifiers, validate all tables and quality gates, and
publish an immutable manifest only at the destination's supported commit
boundary.

The implementation and persisted contracts are organization-neutral. Adopter
names, catalog products, namespaces, IAM roles, endpoints, and policy evidence
are deployment configuration, not source constants. This preserves a clean
open-source release boundary and avoids requiring downstream forks.

## Consequences

- Temporal and journey behavior can be validated without a streaming system.
- The synthesis engine is independent of vendor SDKs and destinations.
- Cross-destination atomicity is not implied.
- Iceberg data and metadata files are stored in S3; specifications still carry
  only registered destination IDs and never buckets, URIs, or credentials.
- Atomic multi-table append and replace-snapshot use
  `POST /v1/{prefix}/transactions/commit`, with a deterministic manifest ID as
  the idempotency key and snapshot metadata as the recovery record.
- A catalog without the bundle transaction must not be presented as satisfying
  atomic multi-table acceptance. Any weaker recovery contract requires an
  explicit product exception.
- `atomic_create_enabled` is false by default and may be enabled only for a
  registered catalog that passes the absent-table bundle integration gate and
  supplies a non-secret `atomic_create_capability_ref` to that evidence.
  The standard Apache REST fixture supports the multi-table update boundary but
  rejects an absent staged-create bundle. Chitral therefore fails `create`
  planning closed for unproven catalogs; it never falls back to sequential
  table commits.
- Kafka, live pacing, schema registry, and delivery semantics require a
  separate PRD.
