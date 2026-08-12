# Phase 8 Execution Evidence — Scale Validation and Controlled Pilot

- **Phase:** 8
- **Agent/owner:** Codex / external pilot owners unassigned
- **Branch/base commit:** working tree based on `more_features`
- **Started:** 2026-08-11
- **Recorded:** 2026-08-11
- **Result:** in progress; local engineering controls implemented, controlled
  pilot and external sign-off not complete

## Gate status

Phase 8 is deliberately not marked complete. Phase 7 automated evidence passes,
but product/design UAT is unsigned. No pilot users, deployment identity boundary,
approved corpus, destination registration, retention policy, support owner, two
adopter scenarios, or product/platform/privacy/security/SRE sign-offs were
provided. Those decisions cannot be fabricated by an open-source implementation.

The code below materially closes the local P8 execution risks while preserving
the isolated-development restriction.

| Requirement | Status | Implementation/evidence |
|---|---|---|
| `P8-01` | Local pass | Static three-table policy removed. All legacy and versioned requests compile to a credential-free plan, enforce 50-table emergency admission, known rows/bytes before queue, unknown rows/bytes after aggregate profiling, journey expansion, and final/during-write byte checks. The capability contract advertises server limits. |
| `P8-02` | Isolated-node pass | Migration `0004` adds durable snapshots and append-only events. Updates use revision CAS; records include status, stage/attempt, heartbeat, deadline, cancellation, safe diagnostics, spec/version, artifact/manifest pointer, quality, and publication. Startup reconciles stale work failed/unpublished. The embedded worker cannot replay credentials and therefore fails closed; no approved external queue runtime was supplied. |
| `P8-03` | Conditional | Cooperative cancellation, persisted deadline, table/row/estimated-byte/disk/output/concurrency caps, bounded batches/spill, and saved-destination allowlist are enforced. Hard per-job CPU/RSS isolation requires a process/container worker runtime and remains a pilot blocker. |
| `P8-04` | Local pass | Durable trace endpoint returns stage/state transitions and elapsed milliseconds without payloads. Aggregate metrics expose only bounded status/stage dimensions. Structured logs use opaque execution IDs/status/stage. Status returns revision, attempt, deadline, and update time. |
| `P8-05` | Partial | 50-table/200-edge compiler and million-row temporal/journey benchmarks pass. Restart reconciliation, stale CAS, deadline, cancellation, disk/output cap, allowlist, migration, compatibility, live PostgreSQL/MySQL/MongoDB connector, and Iceberg REST/S3 tests pass. The full fault matrix, soak/concurrency corpus, security review, and two adopter pilots remain pending. |
| `P8-06` | Local pass | `docs/runbooks/generation-operations.md` and `generation-user-guide.md` document restrictions, limits, observe/cancel/reconcile/cleanup flows, switches, rollback, and fail-closed Iceberg create. Deployment-local owners are intentionally not invented. |
| `P8-07` | Blocked externally | Product, data-platform, privacy, security, and SRE owners must sign the exact allowlisted pilot boundary. |

## Scope delivered

- `generation/admission.py`: pure estimates and compiled/profiled admission plus
  cooperative local artifact quota.
- `models/generation_execution.py` and migration `0004`: durable privacy-safe
  snapshots and append-only events.
- `core/jobs.py`: persistence, optimistic CAS, deadline, cancellation,
  concurrency quota, restart reconciliation, durable TTL cleanup, traces,
  aggregate metrics, and structured transition logs.
- `api/synthetic.py`: universal ephemeral legacy compilation, admission before
  queue and after profile, disk/output checks, allowlist, 429 concurrency,
  durable execution fields, trace, and metrics endpoints.
- Capability/frontend synthesis selection use the server table cap; no static
  three-table restriction remains.
- Architecture, backend configuration, operator runbook, and user guide are
  updated with organization-neutral policies.

## Pre-check evidence

1. Phase 0–6 evidence passes. Phase 7 automated code/regression evidence passes;
   its product/design UAT remains unsigned.
2. No generally reachable identity/authorization boundary is present. The
   implementation remains restricted to one isolated API process.
3. No approved pilot users, corpus/canaries, destinations, retention, maximum
   deployment scale, support owner, or success metrics were supplied.
4. Existing deterministic baseline and Phase 3/4 benchmarks were reused with
   immutable synthetic fixtures; no source data was used.
5. Iceberg REST/S3 remains the Lakehouse architecture. Create stays disabled
   without exact catalog/version atomic multi-table-create evidence.

## Automated checks recorded so far

```text
uv run ruff check app tests migrations
PASS

uv run ruff format --check app tests migrations
PASS after mechanical formatting

uv run mypy app
PASS: no issues in 120 source files

focused persistence/admission/migration/API suite
53 passed, 1 warning in 3.93s

affected synthetic/source/spec API suite
54 passed, 179 warnings in 9.74s

uv run pytest -q
680 passed, 90 skipped, 332 warnings in 26.29s

npm run lint && npm run test:unit && npm run build
PASS; 11 unit tests; Vite build pass
main bundle 2,092.95 KiB (629.44 KiB gzip) remains a P2 warning

npx playwright test e2e/synthesis-panel.spec.ts --project=chromium --retries=0
5 passed in 13.4s

make test:e2e
36 passed, 2 environment-dependent connector flows skipped in 1.4m

live PostgreSQL/MySQL/MongoDB connector matrix
74 passed, 37 deselected, 60 warnings in 10.02s

make test-iceberg
2 passed, 1 warning in 3.23s
- existing journey bundle: atomic commit and recovery through Iceberg REST/S3
- absent multi-table create: fail closed on the standard REST fixture

npm audit
0 vulnerabilities
```

The live connector and Iceberg suites used isolated Docker fixtures; all test
containers, networks, and volumes were removed after validation. The disposable
Playwright seed now explicitly removes generation specs,
versions, executions, and events through `--reset-program-state`; ordinary
marketing seeding preserves them. This prevents cross-run pagination/orphan-job
pollution. Browser connector flows remain explicitly separate because they need
their own external environment, while the backend connector matrix is green.

## Performance and resource evidence

The following command used synthetic immutable fixtures on the local macOS ARM
development host:

```text
TEMPORAL_BENCHMARK_ROWS=1000000 \
JOURNEY_BENCHMARK_ROOT_ROWS=1000000 \
uv run pytest \
  tests/benchmarks/test_generation_spec_compiler.py \
  tests/benchmarks/test_temporal_generation.py \
  tests/benchmarks/test_journey_generation.py -q -s
3 passed in 2.87s
```

| Workload | Result |
|---|---|
| 50 datasets, 200 relationships, 100 compiles | 0.229374 s; 435.97 compiles/s; 176,816,128 peak RSS bytes; deterministic plan hash |
| Four-table temporal, 1,000,000 rows | 0.598551 s temporal; 1,670,700.6 rows/s; -2.95% measured overhead; 436,502,528 peak RSS bytes; zero temporal violations |
| Campaign journey, 1,000,000 roots | 1,750,536 logical rows in 0.786440 s; 2,225,897.69 rows/s; 731,136,000 peak RSS bytes; zero delay violations |

These are repeatable local evidence, not adopter capacity promises. The required
10K/1M/pilot-representative matrix, wide/JSON/composite/time shapes,
multi-job soak, injected connector failures, injected object-store failures, and pilot hardware
envelopes remain incomplete.

## Compatibility

- Legacy synthesis accepts more than three tables but is still bounded by the
  server-advertised 50-table emergency cap and compiler/profile estimates.
- The request/accepted-artifact contracts are unchanged. Status adds optional
  durable operational fields.
- Generation specification and version tables are unchanged. Migration `0004`
  is additive and downgrades by removing execution telemetry only.
- Existing relational users are not required to configure journey semantics.
- Iceberg append/replace behavior and its independent destination registry are
  unchanged; create remains fail-closed.

## Security and privacy review

- Execution persistence contains no credentials, request body, source rows,
  preview samples, connector URI, or arbitrary destination configuration.
- Trace and metric dimensions are status, stage, event type, attempt, duration,
  and opaque execution ID only.
- Specifications cannot weaken destination allowlists. Saved sink allowlisting
  is server controlled; Iceberg retains its own frozen registered policy.
- The service remains unauthenticated and therefore must not be network-exposed
  beyond the approved identity/authorization boundary.
- Full source-canary, path/identifier fuzz, authorization-boundary penetration,
  dependency/security scan, and external privacy/security review remain pending.

## Rollback

Disable all generation feature flags and Lakehouse publication to stop new
versioned work. Set `GENERATION_EXECUTION_MAX_ACTIVE_JOBS=0` as an additional
admission stop. Running work should be cancelled through the API before restart.
Migration `0004` can be downgraded to `0003`; this deletes execution telemetry,
not semantic datasets, relationships, specifications, versions, or accepted
Parquet/Lakehouse data. Do not downgrade while work is pending/running. Durable
accepted files remain readable independently.

## Open risks and decisions required

| Risk/decision | Severity | Required owner/action |
|---|---|---|
| Phase 7 product/design UAT unsigned | Release gate | Product/design accepts isolated workflow and 200% zoom behavior |
| No deployment identity/RBAC/tenant boundary | P1 if exposed | Deployment/security owner supplies and tests isolated allowlist boundary |
| No hard per-job CPU/RSS isolation in embedded threads | P1 for uncontrolled pilot | Platform/SRE selects approved process/container queue worker and limits |
| Embedded restart cannot replay secret-bearing source work | Accepted fail-closed locally | Queue/runtime owner defines encrypted reference/lease and retry contract if automatic replay is required |
| Destination IDs, IAM, retention, catalog evidence absent | Pilot blocker | Data platform registers exact portable deployment policy; keep Iceberg create disabled otherwise |
| Full fault-injection/soak/security matrix incomplete | Pilot blocker | CI/platform/security execute retained matrix and canary scans; the live PostgreSQL/MySQL/MongoDB and Iceberg REST/S3 compatibility suites already pass |
| Two adopter-domain pilots absent | Pilot blocker | Product supplies approved scenarios, success measures, and acceptance owners |
| Product/data platform/privacy/security/SRE signatures absent | Pilot blocker | All owners sign the limited scope |
| Main frontend chunk about 2.09 MiB | P2 | Profile loading and code-split before pilot UX capacity gate |

## Exit-criteria attestation

- **Fail/pending — Two approved adopter scenarios have not been supplied or run.**
- **Partial — Local accepted runs preserve quality invariants; adopter/privacy
  corpus evidence is absent.**
- **Partial — Million-row and maximum graph envelopes pass; full soak/admission
  matrix and pilot capacity limits are not documented.**
- **Pass for embedded fail-closed restart — stale work becomes failed and
  unpublished; full fault injection at every output boundary is still pending.**
- **Pass locally — traces, aggregate metrics, and runbooks let an operator
  identify, cancel, reconcile, and clean without source inspection.**
- **Pass — existing snapshot behavior remains compatible.**
- **Fail/pending — required owner signatures are absent.**
- **Pass — broader production remains blocked behind the separate identity,
  tenancy, secrets, compliance, SRE, and disaster-recovery gates.**

Phase 8 remains open. The repository is a substantially safer isolated pilot
candidate, not a production-approved or controlled-pilot-approved system.
