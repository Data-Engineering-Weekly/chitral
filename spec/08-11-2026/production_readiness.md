# Production Readiness Execution Plan

- **Document date:** 2026-08-12
- **Status:** Approved backlog for later execution; no production approval is
  implied by this document
- **Applies after:** Temporal and journey synthesis Phases 0–8
- **Current boundary:** Local or isolated single-process use only
- **Target:** A secure, recoverable, observable, capacity-tested deployment that
  can be operated by an adopter under an explicitly approved tenant boundary

## 1. Purpose

This document is the separate production-hardening program deferred by the
temporal and journey synthesis PRD. It converts the remaining production risks
into sequential implementation phases that coding agents can execute without
guessing security policy, persistence behavior, worker semantics, or release
criteria.

The existing implementation already provides immutable generation
specifications, deterministic and bounded temporal/journey engines, durable
single-node execution records, admission controls, privacy-safe traces,
Parquet publication, and an Iceberg REST/S3 adapter. Those capabilities are the
baseline, not evidence that the service is ready for public or shared use.

This plan is organization-neutral. Product names, tenant IDs, identity issuers,
cloud accounts, catalogs, buckets, regions, approval systems, and on-call names
are deployment configuration or adopter-owned evidence. They must never be
hard-coded into the open-source runtime.

## 2. Non-negotiable architecture decisions

1. **Apache Iceberg on S3 through an Iceberg REST catalog remains the
   Lakehouse architecture.** Downloadable Parquet remains the portable default.
2. **Lakehouse create remains disabled by default.** It may be enabled only for
   an exact registered catalog product and version with retained evidence that
   one transaction atomically creates every table in a bundle. Sequential
   multi-table create is never an acceptable fallback.
3. **API and execution processes are separated before production.** Adding web
   workers to the current embedded thread pool is not a production scaling
   strategy.
4. **Execution is at-least-once; effects are idempotent.** A retry uses the same
   immutable plan, seed, execution identity, checkpoints, and publication
   identity. Accepted publication occurs at most once.
5. **Secrets are references, never payload data.** Credentials, tokens, source
   rows, samples, connector URIs containing credentials, and secret values are
   not persisted in specifications, execution records, traces, or logs.
6. **Every persisted and external resource is tenant scoped.** A deployment may
   support one tenant, but it still supplies an explicit tenant context so a
   later shared deployment does not depend on implicit global ownership.
7. **Authorization is server enforced.** UI hiding, request-provided roles,
   bucket prefixes, and catalog namespaces are not authorization boundaries.
8. **Generated output stays unpublished until validation and quality gates
   pass.** Failure, cancellation, deadline, lease loss, and process termination
   leave output unpublished and eligible for bounded cleanup.
9. **Resource isolation is enforced outside Python.** Cooperative checks remain
   useful, but production CPU, memory, process, filesystem, and network limits
   require a process/container boundary.
10. **Determinism and privacy cannot be traded for throughput.** Optimizations
    must preserve canonical logical hashes and all integrity/temporal/journey
    constraints.

## 3. Release levels and phase order

| Level | Meaning | Required phases |
|---|---|---|
| `L0` | Local/isolated development; current state | Existing Phases 0–8 local evidence |
| `L1` | Allowlisted, authenticated controlled pilot | `PR-00` through `PR-07`, plus pilot subset of `PR-08` and `PR-09` |
| `L2` | Supported production for an approved deployment profile | `PR-00` through `PR-10` |
| `L3` | Shared multi-tenant production | `L2` plus shared-tenancy tests and approvals in `PR-01`, `PR-04`, `PR-06`, and `PR-10` |

Phases are sequential gates:

| Phase | Name | Primary result |
|---|---|---|
| `PR-00` | Scope, ownership, threat model, and baseline | Frozen production profile and measurable release boundary |
| `PR-01` | Identity, authorization, and tenant isolation | Authenticated tenant-scoped API and UI |
| `PR-02` | Secrets, destinations, and network policy | Reference-only secrets and deny-by-default egress |
| `PR-03` | Durable queue and isolated workers | Recoverable execution outside the API process |
| `PR-04` | Production metadata persistence | PostgreSQL correctness, pooling, migrations, and HA behavior |
| `PR-05` | Iceberg/S3 production publication | Registered destinations, IAM, encryption, retention, and reconciliation |
| `PR-06` | Security, privacy, and audit | Verified controls, audit trail, scanning, and data lifecycle |
| `PR-07` | Observability, SLOs, and operations | Actionable telemetry, alerts, dashboards, and runbooks |
| `PR-08` | Failure recovery and disaster recovery | Fault-tested reconciliation, backup, restore, RPO, and RTO |
| `PR-09` | Capacity, performance, fairness, and cost | Published capacity envelope and stable soak results |
| `PR-10` | Release engineering, pilots, and production approval | Reproducible release plus adopter and owner sign-off |

An agent may prototype later-phase code behind a disabled flag, but a phase is
not complete until all earlier gates and its own exit criteria pass.

## 4. Rules for every implementing agent

The repository-level `AGENTS.md` and
`spec/08-11-2026/engineering-and-agent-standard.md` remain normative. In
addition, every production-readiness phase must follow these rules.

### 4.1 Pre-change protocol

1. Read this entire document, the prior phase evidence, `backend/ARCHITECTURE.md`,
   and the affected runbooks.
2. Run `git status --short`; preserve unrelated work and secrets.
3. Run the common backend, frontend, and migration baseline. Record inherited
   failures before changing code.
4. Create `spec/08-11-2026/evidence/production-readiness-phase-<nn>.md` from
   `execution-evidence-template.md`.
5. Confirm the external decisions listed in the phase pre-check. If a decision
   changes persisted semantics or the security boundary, stop rather than
   inventing it.
6. State the exact requirement IDs being implemented and all deferrals.

### 4.2 Python and data-engineering standard

- Use Python 3.12 and complete parameter/return annotations. New production
  packages must pass strict MyPy; `Any` is limited to narrowed library
  boundaries.
- Prefer frozen, slotted dataclasses internally; Pydantic v2 at API/config
  boundaries; `Protocol` for identity, queue, secret, storage, and policy
  adapters; and closed enums for states and decisions.
- All state transitions use transactions or compare-and-set. Never implement
  check-then-write concurrency in application memory.
- Use timezone-aware UTC, monotonic time for elapsed durations, and persisted
  UTC instants for leases/deadlines.
- Keep graph work `O(V + E)` plus documented validation cost. Generation and
  publication remain streaming, with bounded queues, batches, retries, open
  files, connections, and retained state.
- Do not add per-row ORM writes, per-row Pydantic parsing, `iterrows`, global
  random state, unbounded in-memory collections, unbounded executor queues, or
  an object per generated row on a hot path.
- Network calls require explicit connect/read/total timeouts, bounded retry for
  classified transient errors, jitter, cancellation boundaries, and sanitized
  typed errors.
- SQL uses parameter binding and least-privileged transactions. Tenant filters
  are applied by repository/policy boundaries, not scattered handler code.
- Tests cover batch-boundary invariance, parallel/retry determinism, resource
  bounds, and cleanup. Performance evidence records rows/second, latency, peak
  RSS, CPU, bytes, part count, open connections, and environment.

### 4.3 API and compatibility standard

- New request models reject unknown fields. Mutations use idempotency keys or a
  naturally idempotent version contract.
- Return stable error codes and safe messages. Use `401` for missing/invalid
  identity, `403` for denied actions, `404` when existence must not leak, `409`
  for state/version conflicts, `413` for hard size caps, and `429` for quotas.
- List endpoints are tenant-scoped, paginated, bounded, and deterministically
  ordered.
- Additive migrations and expand/migrate/contract rollout are required. Old and
  new application versions must coexist for the declared deployment window.
- OpenAPI, frontend types, compatibility fixtures, operator documentation, and
  rollback procedures change with public contracts.

### 4.4 Mandatory post-checks

Run the repository-prescribed commands; never substitute `pip` or direct
`python -m pytest` for `uv`:

```bash
cd backend
source .venv/bin/activate
uv run ruff check app tests migrations
uv run ruff format --check app tests migrations
uv run mypy app tests
uv run pytest

cd ../frontend
npm run lint
npm run test:unit
npm run build

cd ..
make test:e2e
git diff --check
```

Run Docker-backed connector and Iceberg suites for changes to connectors,
workers, persistence, outputs, secrets, networking, or deployment. Run a clean
upgrade from every supported database revision. A skipped mandatory gate leaves
the phase open.

## 5. Phase `PR-00` — Scope, ownership, threat model, and baseline

### Outcome

A frozen, reviewable deployment profile defines what “production” means for the
first adopter. Agents and reviewers have named owners, measurable SLOs, data
classifications, and an agreed threat model before controls are implemented.

### Requirements

- `PR00-01` Define the supported deployment mode: isolated single-tenant or
  shared multi-tenant. Public anonymous access is prohibited in both.
- `PR00-02` Record identity issuer, metadata database, worker runtime, secret
  provider, network boundary, regions, Iceberg REST catalog product/version,
  S3 destination registrations, retention classes, and encryption ownership.
- `PR00-03` Classify profiles, specifications, previews, execution metadata,
  staged artifacts, accepted synthetic data, logs, backups, and audit records.
- `PR00-04` Produce a data-flow diagram and STRIDE-style threat model covering
  browser, API, metadata database, workers, source connectors, secret provider,
  REST catalog, and S3.
- `PR00-05` Define availability, latency, queue-delay, success-rate, RPO, RTO,
  capacity, support-hours, and cost objectives with measurement windows.
- `PR00-06` Inventory licenses and supported versions for Python, Node,
  databases, connectors, PyArrow, PyIceberg, REST catalog, and deployment tools.
- `PR00-07` Freeze immutable benchmark, source-canary, migration, and failure
  fixtures without real customer data.

### Pre-check

1. Confirm existing Phase 0–8 evidence and list each open item without silently
   carrying outdated findings forward.
2. Assign product, platform, data-platform, privacy, security, database, and SRE
   decision owners in deployment-local evidence.
3. Choose the initial release level (`L1`, `L2`, or `L3`).
4. Confirm that the current service remains isolated while this program runs.

### Implementation steps

1. Add a versioned deployment-profile schema containing non-secret identifiers,
   supported modes, quotas, retention classes, feature flags, and dependency
   versions. Validate it in CI.
2. Add an architecture/data-flow document and threat-model register. Each risk
   records likelihood, impact, control, verification, owner, and target phase.
3. Define SLI formulas and measurement sources before choosing alert thresholds.
4. Create immutable fixtures for small, maximum-graph, one-million-row,
   wide/JSON/composite/timezone, connector failure, and output failure cases.
5. Capture a clean baseline: full tests, migration duration, API latency,
   compiler throughput, generation throughput, memory/CPU, output size/parts,
   and frontend loading/interaction metrics.
6. Add a decision log for external choices. Do not encode adopter names or
   credentials in repository-tracked files.

### Post-check and exit criteria

- Every external dependency and owner is named in private deployment evidence;
  portable defaults and schemas remain public and organization-neutral.
- Threats include cross-tenant access, token misuse, SSRF/egress, secret
  leakage, SQL injection, malicious profiles/specs, decompression/path attacks,
  worker takeover, denial of service, partial publication, and backup exposure.
- SLO, RPO/RTO, capacity, and retention targets are numeric and testable.
- Baselines and fixtures are reproducible from a clean checkout.
- No production feature flag or network exposure is enabled by this phase.

### Rollback and evidence

This phase adds documentation, schemas, and tests only. Remove no existing
runtime behavior. Evidence must include the approved deployment profile hash,
threat-model review date, baseline commands/results, and unresolved decisions.

## 6. Phase `PR-01` — Identity, authorization, and tenant isolation

### Outcome

Every browser, API, operator, and worker action has a verified principal,
tenant, role, and authorization decision. Cross-tenant resource access fails
without revealing whether the resource exists.

### Requirements

- `PR01-01` Implement standards-based OIDC authentication with configurable
  issuer, audience, JWKS discovery/cache, clock skew, and key rotation.
- `PR01-02` Define server-owned roles and permissions for viewing, authoring,
  publishing, executing, cancelling, downloading, operating, and administering.
- `PR01-03` Derive tenant/project scope only from verified identity claims and
  server policy; ignore scope or role claims supplied in request bodies.
- `PR01-04` Add tenant ownership to datasets, relationships, profiles,
  specifications, versions, destinations, executions, events, manifests, audit
  records, idempotency records, and artifact prefixes.
- `PR01-05` Enforce tenant and permission policy at a centralized dependency and
  repository boundary, including Web/API, background worker, and operator paths.
- `PR01-06` Use a separate short-lived service identity for workers; browser
  bearer tokens are never forwarded to connectors or stored for replay.
- `PR01-07` Add CSRF protections when cookie sessions are supported; otherwise
  use Authorization headers, strict CORS, and no token persistence in local
  storage.

### Pre-check

1. Approve issuer/audience/claim mapping and token lifetimes; obtain a
   non-production identity test tenant.
2. Approve the role-permission matrix and tenant/project hierarchy.
3. Decide whether the first deployment is single-tenant or shared. Even the
   single-tenant path receives an explicit configured tenant ID.
4. Back up a populated pre-tenant metadata database and inventory every table,
   unique constraint, cache key, artifact path, and log dimension needing scope.

### Implementation steps

1. Create typed `Principal`, `TenantContext`, `Permission`, `PolicyDecision`,
   and `IdentityProvider` boundaries. Keep OIDC verification independent of any
   specific vendor SDK.
2. Add authentication middleware/dependencies that validate signature,
   algorithm allowlist, issuer, audience, expiry, not-before, key ID, and token
   type. Bound JWKS caching and fail closed when keys cannot be validated.
3. Add a single authorization service used by API handlers and workers. Require
   explicit permission checks for read, list, mutation, execution, cancellation,
   download, metrics, reconciliation, and administration.
4. Introduce tenant columns with an expand/migrate/contract sequence:
   nullable/additive columns; deterministic backfill to the configured initial
   tenant; dual-read/write compatibility; tenant-inclusive indexes and unique
   constraints; validation; then non-null enforcement in a later migration.
5. Change repositories so a tenant context is mandatory and automatically
   included in reads/writes. Avoid optional tenant filters.
6. Namespace staging and accepted artifacts by opaque tenant and execution IDs.
   Reject traversal, encoded separators, Unicode confusables, and user-provided
   storage paths.
7. Protect frontend routes and actions using capabilities returned by the
   server, while retaining server-side enforcement as the authority. Implement
   session expiry and actionable `401`/`403` handling.
8. Add append-only audit events for authentication failures, authorization
   denials, privilege changes, publish/execute/cancel/download actions, and
   operator reconciliation. Store no tokens or payload bodies.

### Tests and fault checks

- Unit-test every role/action/resource-state combination and unknown role.
- Test missing, malformed, expired, future, wrong-issuer, wrong-audience,
  wrong-algorithm, unknown-key, rotated-key, and replayed credentials.
- Property/fuzz-test tenant IDs and resource identifiers.
- Run two-tenant API, repository, worker, cache, pagination, artifact-download,
  metrics, and audit tests. A tenant must not infer another tenant's existence
  from status, latency, counts, errors, or object keys.
- Test migration from a populated single-tenant database and rollback during
  every expand/migrate/contract stage.
- Test CORS/CSRF/session expiry and browser refresh flows.
- Run authorization tests concurrently with cancellation, publication, and
  ownership changes to expose time-of-check/time-of-use bugs.

### Exit criteria

- Anonymous access is denied except explicit health/readiness endpoints that
  expose no sensitive state.
- All resources and persistent uniqueness constraints are tenant scoped.
- Cross-tenant automated tests pass through API, repository, worker, object
  lookup, logs/metrics, and recovery paths.
- No bearer token or secret appears in the metadata database, browser storage,
  logs, traces, exceptions, or artifacts.
- Security and product owners approve the permission matrix and evidence.

### Rollback

Disable external exposure first. Roll back application versions only within the
documented dual-read/write window; do not drop tenant columns or constraints.
Restore the isolated deployment boundary if authentication is unhealthy.

## 7. Phase `PR-02` — Secrets, destination registration, and network policy

### Outcome

Workers resolve short-lived credentials from approved references, and all
source/output traffic is constrained to registered destinations over approved
protocols.

### Requirements

- `PR02-01` Define a vendor-neutral `SecretProvider` protocol and opaque,
  tenant-scoped, versioned secret references.
- `PR02-02` Replace production inline credentials with saved connection IDs and
  secret references. Inline credentials remain development-only and are
  rejected by the production profile.
- `PR02-03` Encrypt transport and stored metadata; use workload identity and
  short-lived credentials wherever the provider supports them.
- `PR02-04` Register destinations server-side with connector type, allowed host,
  port, database/catalog, namespace prefix, write policy, retention class, and
  secret reference. Specs may select an ID but cannot override its policy.
- `PR02-05` Enforce deny-by-default DNS/network egress, destination allowlists,
  private endpoints where required, TLS verification, and certificate policy.
- `PR02-06` Support secret rotation without republishing immutable generation
  specs and revoke access without deleting historical execution evidence.
- `PR02-07` Redact credentials and sensitive query/context values at exception,
  log, trace, API, and audit boundaries.

### Pre-check

1. Select the deployment secret provider and workload identity mechanism.
2. Register non-production source, sink, REST catalog, and S3 destinations with
   least-privileged identities.
3. Approve TLS, private networking, DNS, proxy, and egress policy.
4. Inventory current inline-credential and connection-storage paths.

### Implementation steps

1. Add typed secret-reference models containing provider, locator, version, and
   purpose but never secret material. Prevent their string representation from
   exposing sensitive locators where policy forbids it.
2. Implement provider adapters behind `SecretProvider`; include a clearly
   labeled local-development adapter and production conformance tests. Do not
   make one commercial provider part of the domain model.
3. Resolve secrets only inside the worker immediately before connector use;
   keep values scoped to the call, never serialize them, and release references
   promptly.
4. Freeze destination registration snapshots into execution plans using safe
   policy identifiers, while resolving current credential versions at runtime.
5. Validate host/port/protocol/catalog/namespace against the registry after DNS
   resolution and before connecting. Protect redirects and re-resolution from
   bypassing the allowlist.
6. Configure explicit connector timeouts, TLS verification, minimum protocol
   versions, connection caps, retry classification, and sanitized errors.
7. Add rotation/revocation APIs or operator workflow with authorization and
   append-only audit events. Already accepted artifacts remain addressable by
   manifest, not by a live secret.
8. Add automated leak scanners over logs, exceptions, metadata rows, generated
   manifests, frontend bundles, and repository history in CI.

### Tests and fault checks

- Contract-test every secret provider adapter: resolve, unavailable, denied,
  rotated, revoked, expired, malformed reference, timeout, and redaction.
- Test destination-ID substitution, cross-tenant lookup, DNS rebinding,
  localhost/link-local/metadata endpoints, IPv4/IPv6 variants, redirects,
  Unicode hostnames, path traversal, and unapproved namespaces.
- Inject representative secret values and source canaries; assert they never
  appear in APIs, logs, traces, audit events, database snapshots, manifests, or
  downloadable output unless an approved synthetic rule intentionally produces
  a non-source-derived equivalent.
- Verify workers lose access promptly after revocation and recover after a safe
  rotation without spec mutation.

### Exit criteria

- Production mode has no inline-credential execution path.
- Every source and output connection is tenant-scoped, registered, encrypted in
  transit, least privileged, and deny-by-default.
- Rotation, revocation, provider outage, and redaction tests pass.
- Security/data-platform owners approve egress and destination evidence.

### Rollback

Revoke destination registrations and stop new admissions. Keep encrypted secret
references for audit/recovery but never fall back to inline or static
credentials. Existing accepted artifacts are not deleted by rollback.

## 8. Phase `PR-03` — Durable queue and isolated workers

### Outcome

API processes only validate, authorize, persist, enqueue, and report. Separate
workers claim jobs through durable leases and run each execution within enforced
CPU, memory, disk, process, time, and network limits.

### Requirements

- `PR03-01` Define an `ExecutionQueue` protocol with enqueue, lease, heartbeat,
  acknowledge, retry/dead-letter, cancel, and inspect semantics.
- `PR03-02` Provide a portable reference implementation using PostgreSQL leases
  and `FOR UPDATE SKIP LOCKED`, while permitting conforming external queues.
- `PR03-03` Make enqueue plus execution-record creation atomic through an
  outbox/transactional queue pattern.
- `PR03-04` Run workers as separate processes/containers with deployment-owned
  cgroup/resource limits and job-scoped temporary storage.
- `PR03-05` Persist attempts, leases, heartbeats, checkpoints, cancellation,
  deadlines, sanitized failure class, and dead-letter state using CAS.
- `PR03-06` Guarantee idempotent replay and at-most-once accepted publication.
- `PR03-07` Add bounded retry, exponential backoff with jitter, poison-job
  handling, backpressure, and graceful drain/shutdown.
- `PR03-08` Implement fair tenant/project admission so one scope cannot consume
  every worker or queue slot.

### Pre-check

1. Approve the worker/container runtime, database/queue reference
   implementation, resource classes, autoscaling signals, and maximum retry
   policy.
2. Define connector credential-reference lifetime and whether a retry may
   resolve a newer secret version.
3. Freeze the execution state machine and classify each transition as API,
   queue, worker, reconciler, or publisher owned.
4. Confirm deterministic replay fixtures and output idempotency tests pass on
   the embedded baseline.

### Implementation steps

1. Extract pipeline orchestration from FastAPI modules into a typed application
   service with no request/session globals.
2. Introduce queue/outbox tables with tenant, execution, available time, lease
   owner, lease expiry, attempt, priority class, and bounded failure metadata.
   Enforce unique active work for an execution.
3. Commit execution creation and outbox message in one metadata transaction.
   A dispatcher publishes/leases only committed work and marks dispatch using
   CAS; duplicate dispatch is harmless.
4. Add a worker command/application that claims leases, resolves approved
   secret references, heartbeats, checks cancellation/deadline between bounded
   stages/batches, and commits state through the shared transition service.
5. Define checkpoints only at deterministic/idempotent boundaries. Never
   checkpoint live Python RNG objects; reconstruct randomness from stable
   namespaces and logical offsets.
6. Classify failures as retryable connector/storage/queue, non-retryable
   validation/policy/quality, cancelled, deadline, resource-exhausted, or
   internal. Bound diagnostic length and vocabulary.
7. Enforce per-job container CPU/RSS/ephemeral-disk/PID/time/network limits and
   terminate the container after a cancellation grace period. Reconcile a hard
   kill as failed or retryable; never as accepted.
8. Add weighted or quota-based tenant admission, per-destination concurrency,
   queue-depth caps, and backpressure returning `429` with bounded retry hints.
9. Add graceful deploy drain: stop leasing, allow bounded completion, request
   cancellation after deadline, release leases, and reconcile.
10. Remove production use of the embedded `ThreadPoolExecutor`; retain it only
    for explicit local-development mode.

### Tests and fault checks

- Model/property-test legal state transitions and concurrent CAS conflicts.
- Kill API, dispatcher, worker, database connection, and worker container before
  and after every persisted transition and publication boundary.
- Duplicate, delay, reorder, and lose dispatch notifications; assert eventual
  execution or explicit dead-letter without duplicate acceptance.
- Test heartbeat loss, lease theft prevention, clock skew, stale worker,
  cancellation race, deadline race, retry exhaustion, poison job, and drain.
- Execute the same spec/seed across batch sizes, retry points, worker counts,
  and process restarts; canonical logical hashes must match.
- Exceed CPU, RSS, disk, process, and output limits; verify the runtime kills or
  stops the job, preserves safe state, and cleans unaccepted output.
- Soak multiple tenants and destinations; verify fairness and bounded queue,
  connections, threads, processes, file descriptors, memory, and disk.

### Exit criteria

- Restarting or scaling API processes cannot lose, duplicate, or execute work.
- A worker/process/node loss produces deterministic retry or terminal
  reconciliation and never partial accepted publication.
- Hard CPU/RSS/disk/PID/time limits are demonstrated by failure tests, not only
  configuration inspection.
- Queue and tenant fairness limits are measured and documented.
- Embedded execution is rejected by the production deployment profile.

### Rollback

Stop admissions, drain workers, and leave the durable queue intact. Roll back
workers before API producers only within the compatibility window. Never switch
production traffic back to the embedded executor. Reconcile leased/staged work
before resuming.

## 9. Phase `PR-04` — Production metadata persistence

### Outcome

PostgreSQL becomes the supported production metadata store with transactional
tenant isolation, bounded pooling, online-safe migrations, backup compatibility,
and tested failover behavior.

### Requirements

- `PR04-01` Publish supported PostgreSQL versions and connection/TLS policy;
  SQLite remains development-only.
- `PR04-02` Configure bounded pools, transaction timeouts, statement/lock
  timeouts, health checks, connection recycling, and safe retry boundaries.
- `PR04-03` Enforce tenant-inclusive foreign keys, uniqueness, indexes, and
  ownership constraints in the database.
- `PR04-04` Use transactionally correct queue leasing, state CAS, idempotency,
  outbox, audit, and cleanup operations under concurrency.
- `PR04-05` Implement expand/migrate/contract migrations that work during a
  rolling deployment and are tested on production-representative volume.
- `PR04-06` Define backup, point-in-time recovery, retention, encryption, restore
  validation, and schema-version compatibility.
- `PR04-07` Handle primary failover and transient disconnects without replaying
  non-idempotent effects.

### Pre-check

1. Approve PostgreSQL service/version, topology, backup/PITR, encryption,
   connection budget, and maintenance ownership.
2. Measure current table sizes, index needs, query patterns, cleanup volume, and
   expected worker/API concurrency.
3. Create a sanitized production-scale metadata fixture and a populated SQLite
   migration fixture.
4. Confirm tenancy and queue schemas from `PR-01`/`PR-03` are stable.

### Implementation steps

1. Remove production reliance on SQLite-specific behavior. Centralize SQL
   dialect differences and use PostgreSQL-native locking only inside the queue
   repository implementation.
2. Add pool and timeout settings with validated bounds. Expose readiness based
   on a bounded transaction, not merely process liveness.
3. Audit every transaction boundary. Keep external I/O outside database
   transactions; use outbox/receipts for coordination.
4. Add tenant-leading indexes for list/status/cleanup/audit queries and partial
   indexes for active/leaseable work. Validate plans with representative data.
5. Implement idempotency-key storage with tenant, operation, request hash,
   result reference, expiry, and unique constraint.
6. Add a migration compatibility matrix: old app/new DB, new app/old DB during
   expansion, rolling worker/API versions, fresh install, upgrade, interrupted
   migration, and downgrade where safe.
7. Add backup/restore verification that checks semantic row counts, hashes of
   immutable specs/plans, execution/event consistency, ownership, and accepted
   manifest references.
8. Add scheduled cleanup in bounded pages using indexed predicates and lease
   protection. Record cleanup watermark and metrics.

### Tests and fault checks

- Run all persistence/API/worker tests against live PostgreSQL, not SQLite
  emulation.
- Stress concurrent draft edits, publication, enqueue, lease, cancellation,
  cleanup, idempotency keys, and tenant isolation.
- Inject deadlocks, serialization conflicts, statement timeouts, pool
  exhaustion, primary failover, network interruption, and read-only mode.
- Restore backups to an isolated environment and perform application-level
  integrity verification within RPO/RTO targets.
- Measure migrations at representative scale and prove they respect the
  approved lock/downtime budget.

### Exit criteria

- No production path depends on `create_all`, SQLite locking, or process-local
  uniqueness.
- PostgreSQL concurrency, failover, backup/restore, and migration matrices pass.
- Query latency and pool saturation remain within documented limits at peak
  expected concurrency.
- Database and SRE owners approve recovery and operational evidence.

### Rollback

Use expand/migrate/contract rollback boundaries; never down-migrate destructive
contracts during an incident. Stop writers before restoring data. Reconcile
queue leases and Iceberg receipts after any point-in-time restore.

## 10. Phase `PR-05` — Iceberg REST/S3 production publication

### Outcome

Approved workers publish to tenant-scoped registered Iceberg namespaces and S3
prefixes with least privilege, encryption, verifiable receipts, lifecycle
controls, and safe recovery from ambiguous failures.

### Requirements

- `PR05-01` Register the exact REST catalog product/version and feature evidence;
  use SigV4 or another approved workload-identity mechanism through a portable
  authentication adapter.
- `PR05-02` Enforce tenant-specific catalog namespaces, S3 prefixes, regions,
  KMS keys, write modes, partition policies, schema policies, quotas, and
  retention classes from the destination registry.
- `PR05-03` Maintain exact-schema validation, bounded part planning, checksum
  validation, quality attestation, deterministic manifest/receipt identity, and
  single-transaction existing-table append/replace.
- `PR05-04` Reconcile ambiguous REST/catalog/S3 responses without duplicate
  rows, partial accepted bundles, or unsafe deletion.
- `PR05-05` Define lifecycle and garbage collection for staging, orphan files,
  snapshots, manifests, and accepted data with legal-hold awareness.
- `PR05-06` Keep multi-table create disabled unless exact catalog/version
  evidence proves atomicity under success, timeout, retry, and process failure.
- `PR05-07` Add destination and tenant rate limits plus object/file/byte budgets.

### Pre-check

1. Data platform registers a non-production catalog, warehouse, S3 bucket/prefix,
   KMS key, namespace, retention class, and least-privileged worker identity.
2. Confirm whether the exact catalog supports transactional existing-table
   append/replace and separately whether it supports atomic absent-table bundle
   creation. Absence of proof means create stays off.
3. Approve schema evolution policy. The current default is exact schema with no
   implicit evolution.
4. Approve partition transforms and cardinality limits; identity partitioning
   remains the portable baseline.

### Implementation steps

1. Version the destination-registration contract and freeze its non-secret
   policy snapshot/hash into each execution.
2. Validate catalog URI, warehouse, namespace, table map, S3 prefix, region,
   encryption, write policy, schema, partitioning, and feature evidence before
   any write.
3. Use workload credentials scoped to the registered namespace/prefix. Separate
   read/catalog/commit/object-cleanup permissions when supported.
4. Record intent and deterministic receipt before/around commit so an ambiguous
   response can query the catalog and decide accepted, retryable, or failed
   without recommitting.
5. Add bounded multipart upload, abort, timeout, retry, checksum, part-count,
   file-size, and total-output handling. Never list or delete a broad bucket
   prefix.
6. Build a reconciler that compares execution, manifest, catalog snapshot
   properties, table coverage, checksums, and receipt. It may delete only
   registered, unaccepted, job-scoped staging objects after retention/lease
   checks.
7. Implement lifecycle reporting and dry-run cleanup before actual deletion.
   Accepted-data expiry is deployment policy and requires audit/authorization.
8. Keep `atomic_create_enabled=false` in defaults. Enabling requires a signed
   deployment registration referencing exact automated evidence; a request or
   spec cannot enable it.

### Tests and fault checks

- Run the live REST/S3 suite for append, replace, schema mismatch, partition
  mismatch, retries, receipts, corruption, cleanup, and tenant boundaries.
- Inject failure before/after every upload, manifest, REST transaction, catalog
  commit, response, receipt, and cleanup boundary.
- Test credential expiry/rotation, access denied, throttling, KMS denial, region
  mismatch, network partition, timeout, object corruption, and concurrent
  commits.
- Assert no accepted state unless every declared table resolves to the same
  bundle transaction/receipt and validates physically.
- For any proposed create enablement, repeat the full fault matrix on the exact
  catalog build. A happy-path API claim is insufficient evidence.

### Exit criteria

- Existing-table append/replace is atomic, idempotent, encrypted, tenant scoped,
  observable, and recoverable under the complete fault matrix.
- Staging/orphan/accepted lifecycle and ownership are documented and tested.
- S3/catalog/KMS permissions pass least-privilege review.
- **Create remains disabled unless the independent create evidence gate passes.**
- Data-platform, security, privacy, and SRE owners sign destination evidence.

### Rollback

Disable `LAKEHOUSE_PUBLICATION_ENABLED`, stop admissions, and reconcile receipts.
Do not manually roll back Iceberg by deleting S3 objects. Use catalog-supported
snapshot operations under an audited operator procedure. Never delete accepted
bundles during application rollback.

## 11. Phase `PR-06` — Security, privacy, audit, and data lifecycle

### Outcome

Security and privacy controls are demonstrably effective across inputs,
profiles, execution, generated outputs, operational data, and dependencies.

### Requirements

- `PR06-01` Convert the `PR-00` threat model into automated controls/tests and a
  tracked remediation register with severity and service-level deadlines.
- `PR06-02` Define privacy policies for profiling, direct identifiers, previews,
  optional model calls, generated output, telemetry, and evidence.
- `PR06-03` Implement tamper-evident, tenant-scoped audit events for security and
  data actions with retention and access controls.
- `PR06-04` Validate all structured inputs, identifiers, archives, paths, SQL
  names, URLs, catalog namespaces, JSON, and uploaded metadata with strict caps.
- `PR06-05` Add SAST, dependency/license, secret, container, IaC, and dynamic API
  scanning with severity gates and an exception-expiry process.
- `PR06-06` Implement deletion/retention workflows for metadata, staged data,
  accepted artifacts, logs, audit records, and backups, including legal holds.
- `PR06-07` Document incident response for secret leakage, cross-tenant access,
  malicious input, data leakage, and unauthorized publication.

### Pre-check

1. Privacy owner approves data classification, identifier policy, retention,
   deletion, legal hold, and source-canary corpus.
2. Security owner approves threat model, severity definitions, scanner set,
   penetration-test scope, and exception process.
3. Inventory every log/tracing/error/audit sink and optional outbound model path.
4. Confirm identity, secret, network, worker, database, and Lakehouse boundaries
   from prior phases are deployed in the test environment.

### Implementation steps

1. Centralize safe diagnostics and redaction with typed allowed fields. Prefer
   allowlisting telemetry fields over regex-only redaction.
2. Add input budgets before parsing/decompression and semantic budgets after
   parsing. Reject recursive/deep JSON, oversized strings/collections, invalid
   Unicode/control characters, unsafe archives, and identifier/path ambiguity.
3. Add source canaries and privacy invariants to profile, preview, generation,
   Parquet, Iceberg, API, database, log, trace, audit, and failure evidence tests.
4. Add optional-output policy enforcement: external model calls remain explicit,
   registered, encrypted, minimized, off by default, and independently approved.
5. Make audit events append-only with actor/service principal, tenant, action,
   resource type/opaque ID, decision/result, policy/version, timestamp, and
   correlation ID. Exclude payloads, tokens, source values, and credentials.
6. Implement authorized retention/deletion jobs with dry-run, idempotency,
   bounded batches, legal-hold checks, receipts, and reconciliation across
   metadata/object/catalog systems.
7. Pin and scan dependencies/images; generate an SBOM and provenance for each
   release. Block unresolved critical/high findings unless a time-bounded signed
   exception exists.
8. Perform independent penetration testing and remediate P0/P1 findings before
   proceeding.

### Tests and fault checks

- Fuzz Pydantic/API/identifier/path/URL/SQL/catalog/archive/JSON boundaries and
  run property tests for size/depth limits.
- Test injection, SSRF, traversal, unsafe redirects, header abuse, request
  smuggling assumptions, CORS/CSRF, broken object authorization, rate-limit
  bypass, decompression bombs, and malicious schemas/profiles.
- Run source-canary and secret-canary scans over every persisted/transmitted
  artifact and failure mode.
- Test audit completeness, ordering, tenant access, tamper detection, retention,
  and unavailability behavior.
- Test deletion against active leases, accepted snapshots, legal holds, partial
  failure, retry, restore, and backup expiry.

### Exit criteria

- No open P0/P1 security, privacy, correctness, or data-loss finding.
- Scanner gates, SBOM/provenance, penetration tests, redaction, canaries, and
  authorization tests pass on the release candidate.
- Audit and lifecycle workflows are complete, access controlled, idempotent,
  recoverable, and approved.
- Any accepted lower-severity exception has owner, mitigation, expiry, and
  monitoring.

### Rollback

Security control failure triggers admission stop and isolation, not fallback to
an insecure path. Preserve audit evidence under incident policy. Disable
affected connectors/destinations and rotate/revoke credentials as appropriate.

## 12. Phase `PR-07` — Observability, SLOs, and operations

### Outcome

Operators can detect, diagnose, contain, reconcile, and communicate failures
without viewing source data or relying on unbounded/high-cardinality telemetry.

### Requirements

- `PR07-01` Instrument API, queue, worker, connector, compiler, generation,
  quality, staging, publication, cleanup, database, catalog, and S3 boundaries
  with OpenTelemetry-compatible metrics/traces/log correlation.
- `PR07-02` Implement SLIs and dashboards for availability, latency, queue delay,
  execution success, publication success, cancellations, retries, saturation,
  cleanup age, and quality/privacy violations.
- `PR07-03` Define bounded metric dimensions. Tenant/job/spec/source values are
  never metric labels; opaque execution IDs appear only in access-controlled
  traces/logs.
- `PR07-04` Add readiness/liveness/startup probes reflecting dependency and
  drain state without leaking configuration.
- `PR07-05` Add actionable multi-window alerts tied to runbooks and ownership.
- `PR07-06` Complete operator procedures for deploy, drain, cancel, reconcile,
  dead-letter, restore, cleanup, destination disable, and emergency shutdown.

### Pre-check

1. Approve telemetry backend, retention/access policy, on-call routing, SLOs,
   and error-budget policy from `PR-00`.
2. Inventory current event/status metrics and remove unsafe or redundant labels.
3. Define stage latency and resource thresholds using measured baselines rather
   than arbitrary defaults.

### Implementation steps

1. Create a typed telemetry vocabulary with stable metric names, units,
   histogram buckets, stages, result classes, and low-cardinality dimensions.
2. Propagate W3C trace context across API, outbox, queue, worker, connector, and
   output boundaries using safe correlation identifiers.
3. Emit duration, rows, bytes, parts, retries, violations, lease age, queue age,
   cleanup backlog, resource pressure, and destination throttling at bounded
   checkpoints.
4. Implement dashboards for service overview, queue/workers, databases,
   connectors, Iceberg/S3, security/privacy, and capacity/cost.
5. Add burn-rate alerts for user-facing SLOs and threshold alerts for imminent
   saturation, stale leases, dead letters, orphan age, audit failure, canary
   leakage, and partial-publication invariant breach.
6. Add synthetic canary executions with no external source data. Ensure canary
   output is isolated and cleaned.
7. Update runbooks with exact observe/decision/action/verification/escalation
   steps and safe rollback switches. Test them in table-top exercises.

### Tests and fault checks

- Contract-test metric names/types/labels and trace propagation.
- Load-test telemetry to prove bounded cardinality, volume, CPU, memory, and
  export queues; telemetry failure must not block or leak generation.
- Trigger each alert in a test environment and verify routing, deduplication,
  runbook link, recovery, and closure.
- Run operator table-tops for stuck queue, worker crash, database failover,
  secret revocation, source outage, S3/catalog ambiguity, privacy canary, and
  emergency disable.

### Exit criteria

- SLOs can be computed from retained telemetry and match sampled ground truth.
- Every P0/P1 operational condition has an alert, owner, runbook, and tested
  mitigation.
- Telemetry contains no source values, tokens, credential locators, raw payloads,
  or unbounded labels.
- On-call operators complete table-tops within the target response time.

### Rollback

Telemetry exporters and dashboards are independently disableable, but minimum
security audit and execution-state recording remain fail-closed where required.
Roll back a noisy instrument without removing the underlying safety invariant.

## 13. Phase `PR-08` — Failure recovery and disaster recovery

### Outcome

The deployment recovers from process, node, zone, metadata database, secret
provider, connector, REST catalog, and S3 failures within approved RPO/RTO and
without accepting partial or corrupt output.

### Requirements

- `PR08-01` Define recovery state and authoritative systems for specs, queue,
  execution events, audit, manifests/receipts, Iceberg catalog, and S3 objects.
- `PR08-02` Automate reconciliation for stale leases, dead letters, incomplete
  staging, ambiguous commits, orphan objects, and metadata/catalog divergence.
- `PR08-03` Implement tested metadata backup/PITR and recovery procedures plus
  configuration/secret-reference recovery.
- `PR08-04` Meet numeric RPO/RTO through restore and regional/zone failure tests
  appropriate to the chosen deployment profile.
- `PR08-05` Ensure recovery is tenant safe, idempotent, auditable, bounded, and
  unable to promote unvalidated output.
- `PR08-06` Maintain a manual break-glass procedure with strong authentication,
  dual approval where required, bounded actions, and full audit.

### Pre-check

1. Approve RPO/RTO, failure domains, backup regions/accounts, encryption-key
   recovery, and responsible incident roles.
2. Map each state item to source of truth, derivable copies, retention, backup,
   and reconciliation logic.
3. Confirm all steady-state metrics/alerts and prior fault tests pass.

### Implementation steps

1. Implement a read-only reconciliation report before automated repair. Compare
   execution/event state, leases, manifests, receipts, catalog snapshots, S3
   checksums, and accepted markers.
2. Add bounded, idempotent repair actions with policy checks and audit receipts.
   Never infer acceptance from files alone.
3. Automate metadata backups/PITR validation and encrypted configuration backup.
   Store no resolved secret values in application backups.
4. Document cold/warm restore ordering: network/identity, metadata database,
   queue/reconciler, secret references, catalog/S3 validation, workers, then API
   admissions.
5. After metadata restore, invalidate/reconcile leases and compare accepted
   publication receipts newer than the restored point before enabling writes.
6. Add chaos/fault scenarios for dependency outage, latency, packet loss,
   throttling, corrupt responses, process/node termination, disk pressure,
   database failover/restore, and catalog/S3 ambiguity.
7. Conduct a full disaster-recovery exercise using isolated accounts/namespaces;
   retain times, decisions, discrepancies, and remediation.

### Tests and fault checks

- Inject failure at every persisted state transition and external output commit
  boundary, including simultaneous failures.
- Restore from full backup and multiple PITR positions; validate immutable
  hashes, tenant ownership, queue state, audit continuity, and accepted outputs.
- Test recovery with expired/rotated credentials and unavailable dependencies.
- Verify repair cannot cross tenant scope, delete accepted data, revive cancelled
  work, bypass quality, or duplicate publication.
- Measure recovery against RPO/RTO and test break-glass revocation.

### Exit criteria

- Full recovery exercise meets RPO/RTO with no unaccounted accepted or lost work.
- Reconciliation classifies every object/execution and requires no source-row
  inspection.
- No injected failure creates partial accepted publication or cross-tenant
  effect.
- Database, data-platform, security, privacy, and SRE owners approve DR evidence.

### Rollback

Recovery tooling defaults to report-only. Disable automated repair and stop
admissions on unexpected classification. Preserve evidence; use scoped,
audited repair rather than broad object deletion or database rewrites.

## 14. Phase `PR-09` — Capacity, performance, fairness, and cost

### Outcome

The deployment has a measured capacity envelope, predictable admission and
fairness behavior, bounded resources under soak, and documented cost drivers.

### Requirements

- `PR09-01` Benchmark compiler, profile, relational, temporal, journey, quality,
  Parquet, and Iceberg paths for the complete representative matrix.
- `PR09-02` Validate hard/admission limits for tables, graph edges, rows/events,
  bytes, width, JSON, keys, horizons, parts, runtime, memory, CPU, disk,
  connections, active jobs, tenant quotas, and destinations.
- `PR09-03` Demonstrate deterministic logical output across worker counts,
  retries, batching, and scaling changes.
- `PR09-04` Run multi-tenant and per-destination fairness tests and document
  throttling/backpressure behavior.
- `PR09-05` Run long soak tests through multiple cleanup, credential rotation,
  deployment, and autoscaling cycles with no unbounded growth.
- `PR09-06` Publish capacity planning and cost models with safe default resource
  classes and measured saturation points.
- `PR09-07` Measure and optimize frontend bundle, startup, large-canvas, and
  journey-workspace interaction performance without reducing accessibility.

### Pre-check

1. Approve pilot/production workload distributions, peak concurrency, latency
   priorities, resource classes, hardware, autoscaling bounds, and cost budget.
2. Freeze benchmark specs and logical hashes from `PR-00`.
3. Confirm observability and failure recovery are active so load failures are
   diagnosable and safe.

### Required matrix

| Dimension | Cases |
|---|---|
| Graph | 1, 10, and 50 tables; sparse and dense up to accepted 200 edges |
| Volume | 10K, 1M, 100M admission boundary, and adopter-representative rows/events |
| Shape | Narrow/wide, high-cardinality/composite keys, nested JSON, branches, null/skew extremes |
| Time | Narrow/long horizons, timezone inputs, highly skewed delays, interval constraints |
| Output | Parquet; Iceberg append/replace; target part sizes; throttled S3/catalog |
| Concurrency | 1, nominal, peak, overload; multiple tenants and destinations |
| Lifecycle | Cancellation, retry, deploy drain, rotation, cleanup, backup during load |
| UI | Cold/warm load, 50-node/200-edge canvas, 200% zoom, supported browsers |

### Implementation steps

1. Add reproducible benchmark/load drivers using synthetic fixtures only.
   Record engine/spec versions, seed, environment, configuration, and commit.
2. Measure per-stage latency/throughput and CPU/RSS/disk/network/connection/file
   use. Profile before changing code.
3. Tune bounded batches, Arrow/Parquet writers, connection pools, worker
   resource classes, queue prefetch/lease, and destination concurrency. Keep
   defaults conservative and configuration validated.
4. Validate admission estimates against actual rows/bytes/peak resources.
   Underestimation beyond the approved margin is a correctness defect; stop at
   runtime hard limits and update estimators.
5. Run overload tests. The system must shed load predictably with `429`, bounded
   queue depth, fair scheduling, and no control-plane starvation.
6. Run at least the approved soak duration through cleanup and autoscaling
   cycles. Track slope of RSS, disk, objects, queue rows, connections, threads,
   descriptors, telemetry buffers, and frontend memory.
7. Code-split measured frontend hot paths and enforce bundle/interaction budgets
   in CI if the existing approximately 2.09 MiB main bundle misses the approved
   target.
8. Publish a capacity guide mapping workload estimates to worker class, expected
   duration, part count, storage, and safe concurrency; include rejection and
   scale-up thresholds.

### Post-check and exit criteria

- The complete matrix passes correctness, privacy, determinism, and recovery
  invariants at nominal and overload conditions.
- No resource exhibits unbounded growth during the approved soak.
- Admission estimates and actual usage stay within documented error budgets;
  hard limits stop excess safely.
- Per-tenant and per-destination fairness meet the approved objective.
- SLOs are met at committed capacity with headroom; saturation and cost curves
  are documented.
- Frontend performance and accessibility budgets pass on supported browsers.

### Rollback

Revert tuning independently from semantic changes. Lower admission/concurrency
and disable optional outputs when limits are exceeded; never weaken quality,
privacy, determinism, or isolation to recover throughput.

## 15. Phase `PR-10` — Release engineering, pilots, and production approval

### Outcome

A reproducible, signed, rollback-capable release completes two approved adopter
pilots and receives all required production approvals for one explicit
deployment profile.

### Requirements

- `PR10-01` Build hermetic, pinned, signed backend/frontend/worker artifacts with
  SBOM, provenance, vulnerability/license results, and immutable version IDs.
- `PR10-02` Implement CI/CD gates for static checks, tests, migrations,
  connectors, Iceberg, security/privacy, performance regression, deployment
  validation, canary, promotion, and rollback.
- `PR10-03` Define infrastructure/deployment configuration without embedding one
  adopter's accounts, domains, identity system, or secrets in the runtime.
- `PR10-04` Use progressive delivery with database compatibility, worker drain,
  feature flags, canaries, automatic halt criteria, and verified rollback.
- `PR10-05` Complete two approved adopter-domain pilots using synthetic or
  privacy-approved profiles and registered destinations.
- `PR10-06` Complete user acceptance, accessibility, operator readiness,
  incident/DR table-tops, support documentation, ownership, and training.
- `PR10-07` Obtain product, platform, data-platform, database, privacy, security,
  legal/compliance where applicable, and SRE sign-off for the exact release and
  boundary.

### Pre-check

1. `PR-00` through `PR-09` evidence is complete with no open P0/P1 issue.
2. Approve pilot users, scenarios, profiles/canaries, destinations, scale,
   success metrics, retention, support/on-call, maintenance window, and
   emergency disable procedure.
3. Freeze the release commit, dependency locks, images, migrations, deployment
   profile hash, destination registrations, and runbooks.
4. Confirm rollback compatibility and restore rehearsal for this exact release.

### Implementation steps

1. Build separate minimal API, worker, and frontend artifacts as non-root,
   read-only where practical, with pinned digests and no build credentials.
2. Generate and sign SBOM/provenance; verify signatures at deployment. Enforce
   critical/high vulnerability, secret, license, and policy gates.
3. Create CI stages in dependency order: fast static/unit; contract/property;
   migrations/PostgreSQL; connector/Iceberg; E2E/accessibility; security/privacy;
   fault/recovery; performance; artifact/signature; deployment smoke/canary.
4. Validate deployment config/schema and policies before rollout. Dry-run
   migrations and confirm backups.
5. Roll out metadata expansion, compatible API, queue/worker, frontend, and
   contract migrations in documented order. Drain workers for incompatible
   changes.
6. Start with all generation/publication flags disabled, then enable for named
   pilot tenants and registered destinations only. Increase traffic/limits in
   measured stages with automatic halt thresholds.
7. Run two pilots end to end: author/publish, preview, execute, cancel, retry,
   quality validation, Parquet, approved Iceberg mode, reconciliation, cleanup,
   audit, retention, and user/operator acceptance.
8. Conduct incident and DR exercises during the pilot. Resolve all P0/P1 and
   document accepted lower risks before production review.
9. Produce a release dossier containing evidence hashes, test/scan/benchmark
   results, migration/rollback, SLO/capacity, incidents, pilot metrics,
   limitations, and signatures.

### Mandatory production checklist

- Authentication, authorization, tenant isolation, service identity, and audit
  are enabled and tested.
- Production inline credentials and embedded workers are disabled.
- PostgreSQL backups/PITR and restore evidence meet RPO/RTO.
- Destination registry, network egress, TLS, workload identity, S3/KMS, catalog,
  schema/partition, and retention policies are approved.
- Iceberg create is still off unless exact catalog/version atomic-create
  evidence is attached to the deployment registration.
- Alerts, dashboards, runbooks, on-call, support, reconciliation, cleanup,
  incident response, and emergency disable are exercised.
- Capacity/soak/fairness/cost limits and admission defaults match the deployed
  worker and dependency capacity.
- Release images/artifacts, SBOM, provenance, signatures, migrations, and
  rollback are verified.
- Two adopter pilots meet all declared success, quality, privacy, and
  operational measures.

### Exit criteria

- Every mandatory CI/CD gate passes from a clean immutable release candidate.
- Both pilots finish with no integrity, temporal, uniqueness, blocking quality,
  privacy, security, tenant-isolation, data-loss, or partial-publication defect.
- SLO/capacity/RPO/RTO targets are met and operational ownership is active.
- All required owners sign the exact version, deployment profile, destination
  set, limits, and known-risk register.
- Production flags are enabled only for approved tenants/capabilities. Approval
  does not automatically authorize public anonymous access, unregistered
  destinations, Kafka, arbitrary scripting, unsupported catalogs, or a broader
  multi-tenant profile.

### Rollback

Halt promotion automatically on a gate breach. Disable generation/publication,
stop admissions, drain workers, reconcile state and receipts, and roll back
application artifacts within the database compatibility window. Prefer forward
database repair over destructive down-migration. Restore metadata only under
the tested DR procedure, then reconcile Iceberg receipts before reopening.

## 16. Cross-phase traceability of current blockers

| Current blocker/risk | Closing phase |
|---|---|
| Product/design UAT and adopter scenarios unsigned | `PR-00`, `PR-10` |
| No deployment identity, RBAC, or tenant boundary | `PR-01` |
| Secrets cannot be replayed safely after restart | `PR-02`, `PR-03` |
| Embedded thread workers lack hard CPU/RSS isolation | `PR-03` |
| Single-node metadata/queue behavior | `PR-03`, `PR-04` |
| Destination IAM, retention, catalog registration absent | `PR-02`, `PR-05` |
| Iceberg absent-table atomic create unproven | `PR-05`; keep disabled unless proven |
| Source/privacy canary and penetration matrix incomplete | `PR-06` |
| Production SLO dashboards, alerts, and ownership absent | `PR-07` |
| Full fault injection, restore, and DR evidence absent | `PR-08` |
| Multi-job soak, fairness, capacity, and UI bundle budget incomplete | `PR-09` |
| Two pilots, supply-chain evidence, and production signatures absent | `PR-10` |

## 17. Evidence and completion protocol

For every phase, the agent must create
`spec/08-11-2026/evidence/production-readiness-phase-<nn>.md` and include:

1. Requirement-to-code/test traceability.
2. Pre-check decisions and their owners, without secrets.
3. Migration and backward/rolling compatibility evidence.
4. Unit, integration, connector, Iceberg, E2E, accessibility, security, fault,
   performance, and soak results required by that phase.
5. Resource measurements and comparison with the prior baseline.
6. Security/privacy review and canary results.
7. Deployment, observability, runbook, rollback, and recovery checks.
8. Open risks with severity, owner, mitigation, and expiry/target phase.
9. Explicit exit-criteria attestation and reviewer signatures.

A phase cannot be marked complete when a mandatory test is skipped, an external
decision is missing, or a P0/P1 correctness, privacy, security, tenant-isolation,
data-loss, or publication-atomicity risk remains. The repository may contain
disabled later-phase code, but evidence—not code presence—advances the release
level.

## 18. Explicitly excluded from automatic production approval

This plan does not automatically approve:

- anonymous/public service exposure;
- arbitrary connector hosts, filesystem paths, S3 buckets, REST catalogs,
  namespaces, schemas, tables, scripts, templates, Python modules, or network
  destinations;
- Kafka delivery or customer-journey streaming semantics;
- copying direct identifiers or source rows into synthetic output;
- Lakehouse sequential create or unproven atomic multi-table create;
- unsupported databases/catalog versions or deployment topologies;
- an adopter, tenant, region, destination, scale, or use case not named in the
  signed production deployment profile.

Any such expansion requires a new threat/capacity/privacy assessment and a
versioned deployment approval. It must not be inferred from completion of the
temporal/journey feature program or from another adopter's evidence.
