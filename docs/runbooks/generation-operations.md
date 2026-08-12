# Generation Operations Runbook

This runbook applies to the organization-neutral, isolated single-node pilot
architecture. It does not authorize public or general multi-tenant exposure.

## Supported boundary

- One API process owns a bounded four-thread generation executor.
- The metadata database durably stores job snapshots and append-only transition
  events. Credentials, source rows, samples, and connector URIs are not stored
  in execution records.
- Downloadable Parquet is the default portable output. Iceberg uses a
  server-registered REST catalog/S3 destination.
- Lakehouse create remains disabled unless the exact catalog/version has proven
  atomic multi-table creation. Never enable sequential create fallback.
- Kafka, arbitrary user scripting, and public self-service remain disabled.

Do not increase web-process count to scale work. A future deployment may bind
the same durable transition contract to an approved external queue/worker, but
that runtime is not supplied by this repository.

## Admission and emergency settings

| Environment setting | Default | Purpose |
|---|---:|---|
| `GENERATION_EXECUTION_MAX_TABLES` | 50 | Conservative emergency table cap |
| `GENERATION_EXECUTION_MAX_ROWS` | 100,000,000 | Compiled/profiled logical-row cap |
| `GENERATION_EXECUTION_MAX_ESTIMATED_BYTES` | 50 GiB | Estimated and final local-output cap |
| `GENERATION_EXECUTION_MAX_ACTIVE_JOBS` | 8 | Pending plus running concurrency cap |
| `GENERATION_EXECUTION_DEADLINE_SECONDS` | 3,600 | Persisted cooperative deadline |
| `GENERATION_WORKER_LEASE_SECONDS` | 120 | Startup stale-worker reconciliation threshold |
| `GENERATION_DESTINATION_ALLOWLIST_ENFORCED` | false | Require registered saved sink IDs |
| `GENERATION_ALLOWED_SINK_IDS` | empty | JSON list of allowed saved sink IDs |

For an allowlisted pilot, enable the destination allowlist and provide only the
approved saved sink IDs. Lakehouse destinations have an additional independent
server-owned registry and namespace allowlist.

Emergency disable switches:

```text
GENERATION_SPECS_ENABLED=false
TEMPORAL_GENERATION_ENABLED=false
JOURNEY_GENERATION_ENABLED=false
GENERATION_PREVIEW_ENABLED=false
LAKEHOUSE_PUBLICATION_ENABLED=false
```

Restart the single API process after changing server configuration. Existing
accepted files remain readable. Unaccepted staged output must not be promoted.

## Observe and diagnose

1. Poll `GET /api/synthetic/jobs/{job_id}`. Record only the opaque job ID,
   status, stage, attempt, revision, deadline, quality, and publication state.
2. Read `GET /api/synthetic/jobs/{job_id}/events`. It returns state/stage
   transitions and elapsed milliseconds, never payload values or progress text.
3. Read `GET /api/synthetic/operations/metrics` for aggregate status counts,
   active stages, and event count.
4. Search structured application logs for `generation_execution_created`,
   `generation_execution_transition`, or `generation_execution_reconciled`
   with the opaque execution ID. Do not add request bodies to log context.

An execution is accepted only when status is `done`, publication is `accepted`,
and the downloadable artifact/registered manifest exists. A `done` status alone
must never be reconstructed by an operator.

## Cancel

Call `POST /api/synthetic/jobs/{job_id}/cancel`. Pending work becomes terminal
immediately. Running work records the request and stops at a bounded cooperative
checkpoint. Cancellation and deadline paths leave publication `unpublished`
and delete local unaccepted artifacts.

If a connector call ignores its own network timeout, cancellation can remain
pending until that call returns. Treat that as a connector incident; do not kill
the process unless all active jobs can be reconciled.

## Restart and reconcile

At startup, pending/running records whose heartbeat is older than the configured
worker lease become `failed` with `unpublished` publication state. This is
deliberately fail-closed: the embedded executor cannot safely reconstruct source
credentials after restart and therefore does not automatically replay work.

Operator procedure:

1. Confirm the reconciled event exists and publication is `unpublished`.
2. Inspect/remove any unaccepted job artifact directory using the repository's
   bounded cleanup mechanism; never delete accepted output.
3. For Iceberg, use the snapshot/receipt reconciliation documented in
   `docs/architecture/iceberg-rest-s3-output.md`. Do not retry table commits
   manually.
4. Submit a new immutable-version execution. Use the same explicit seed for a
   deterministic logical replay.

## Retention and cleanup

Local artifacts expire after one hour and job metadata/events after 24 hours.
Cleanup queries durable records, so it also covers executions not loaded by the
current process. Production adopters must define retention for their registered
object store/catalog separately and must not infer it from local defaults.

## Escalation checklist

Stop new executions and preserve aggregate evidence when any of these occur:

- an accepted run has a relational, temporal, uniqueness, or blocking privacy
  violation;
- a job shows accepted publication after cancellation/reconciliation;
- durable state revision conflicts repeat;
- output exceeds quota before a bounded checkpoint can stop it;
- Iceberg snapshots show a partial or mismatched multi-table bundle;
- logs, traces, or API responses contain source values or credentials.

The pilot owner must identify product, data-platform, privacy, security, and SRE
contacts in deployment-local documentation. This open-source runbook does not
embed organization names or approval systems.
