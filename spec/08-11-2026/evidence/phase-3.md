# Phase 3 Execution Evidence — Temporal Dataset Engine

- **Phase:** 3
- **Agent/owner:** Codex / product owner review pending
- **Branch/base commit:** `more_features` / `f6b9f159c2b6e44a599edbac91902e4e158c1a96`
- **Started:** 2026-08-11
- **Completed:** 2026-08-11
- **Result:** pass

## Scope delivered

Phase 3 adds an internal, feature-disabled temporal executor that preserves the
existing profile-driven relational generator and then enforces compiled
cross-table/event time constraints. It supports both an in-stream fast path for
direct relational anchors and a bounded staged path for predecessor-event,
discriminator, compound-actor, and spill-backed cases. No public execution
route is enabled in this phase.

| Requirement | Implementation | Test/evidence |
|---|---|---|
| `P3-01` | `execute_temporal_dataset` runs the existing `ProfileSynthesizer`, then applies the typed temporal plan before atomic promotion | Fake-artifact integration tests and representative real-engine benchmark |
| `P3-02` | Stateless SplitMix64 sampling is keyed by seed, rule namespace, and stable logical row ID | Exact equality across source and temporal batch sizes |
| `P3-03` | Vectorized UTC-millisecond interval intersection handles multiple anchors, bounds, inclusivity, DATE normalization, and independent rule collection | Boundary, ordering, contradiction, timezone/DST/leap, and collector tests |
| `P3-04` | Existing FK/fan-out/conditioning/unique/JSON behavior remains in `ProfileSynthesizer`; only governed time columns are rewritten | Consolidated relational/golden suite and no-rule byte-exact artifact test |
| `P3-05` | Direct field anchors, parent/entity anchors, predecessor event anchors, compound actors, and same-table discriminator chains resolve across batches | Executor integration matrix |
| `P3-06` | Compiler estimates temporal anchor state and selects `memory` or job-scoped SQLite spill; both indexes are bounded and cleaned up | Forced-spill integration and compiler plan tests |
| `P3-07` | Missing required anchors, impossible intervals, hard base-quality failures, cancellation, and temporal violations abort before publication | Failure/cancellation tests assert no final artifact |

## Pre-check evidence

1. Phase 2 compilation, frozen-plan compatibility, and temporal dependency
   tests were green.
2. The generator's batch, key-selection, quality observation, and atomic writer
   seams were inspected before adding the optional temporal stage.
3. A non-temporal fixed-seed baseline and representative four-table temporal
   workload were captured before optimizing the direct-anchor path.
4. The accepted Phase-2 timestamp fallback policy was implemented as
   deterministic feasible-interval sampling; a missing required anchor never
   falls back silently.
5. `TEMPORAL_CONSTRAINTS_ENABLED` remains false by default.

## Automated checks

Final consolidated gate:

```text
make ci
PASS
- backend: 552 passed, 88 skipped, 292 warnings in 27.04 seconds
- frontend unit: 1 file / 4 tests passed
- Ruff check/format: pass, 164 Python files
- mypy: 164 source files, no issues
- frontend ESLint: pass
- frontend TypeScript/Vite build: pass, 1,917 modules
- npm audit during clean install: 0 vulnerabilities
```

The 88 skips are explicitly container-backed connector integration tests. All
connector-neutral, SQLite, compiler, generator, API, migration, rollback, and
compatibility tests ran in the consolidated gate.

Focused temporal tests cover interval algebra, inclusivity, DATE and timezone
semantics, null reject/propagate/skip behavior, deterministic sampling,
multi-anchor intersection, independent quality collection, in-memory and
SQLite-spill anchors, predecessor events, compound actors, discriminator
storage, zero rows, base-quality rejection, cancellation cleanup, and byte-exact
no-rule behavior.

```text
npx playwright test e2e/synthesis-config.spec.ts --repeat-each=4
16 passed in 48.6 seconds; no retries

make test:e2e
29 passed, 2 skipped in 55.6 seconds; no retries or flaky tests
```

The final browser verification also exposed and repaired an inherited ownership
race: a delayed legacy canvas autosave could replace fields just saved through
the dataset editor. Existing-dataset field ownership now remains with the
dataset API, the PATCH response refreshes canvas state, and a backend regression
test proves a stale `/spec` payload cannot clobber edited fields. The E2E helper
also re-fits an accumulated graph before interacting with an off-screen node.

## Performance and resource evidence

The representative workload uses customers → accounts → orders → transactions,
four physical Parquet tables, one million total rows, and a governed direct
parent timestamp relation. Baseline and temporal runs use the same
`ProfileSynthesizer` and logical inputs.

| Total rows | Baseline | Temporal | Overhead | Temporal throughput | Peak process RSS |
|---:|---:|---:|---:|---:|---:|
| 200,000 | 0.150455 s | 0.177565 s | +18.02% | 1,126,347.57 rows/s | 287,031,296 bytes |
| 1,000,000 | 0.651005 s | 0.622254 s | -4.42% | 1,607,060.46 rows/s | 459,849,728 bytes |

Both observed overheads are below the Phase-3 25% release threshold. Timing
noise can make the fast path slightly faster than the baseline; no performance
claim depends on a negative overhead. The generic complex-event path is bounded
by configured batch size plus admitted anchor state and spills to job-scoped
SQLite when its compiler estimate exceeds the memory limit.

## Compatibility

- **Existing generation:** `temporal_stage=None` is the default and the legacy
  engine path remains byte/logically unchanged.
- **Plans:** Temporal timestamp semantics and state planning are additive,
  defaulted compiled-plan fields; older frozen plans still deserialize.
- **Persistence:** Phase 3 requires no database migration.
- **Outputs:** The internal executor writes private staging artifacts and
  promotes the final directory atomically only after base and temporal checks.
- **API/UI:** No public temporal execution route or journey control was added.

## Security and privacy review

- Anchor state contains only synthetic join/correlation keys and normalized
  timestamps; it is never included in logs or diagnostics.
- Spill databases are created below a job-scoped private staging directory and
  removed on success, failure, or cancellation.
- Diagnostics expose aggregate evaluated/skipped/violation counts and bounded
  quantiles, not source rows, credentials, or connector URIs.
- Output paths are internally constructed and atomically promoted; failure
  cleanup never removes an unknown or pre-existing destination.
- The unauthenticated product remains restricted to the documented
  local/isolated boundary.

## Rollback

1. Keep `TEMPORAL_CONSTRAINTS_ENABLED=false`; this is the default and prevents
   public use of the temporal capability.
2. Remove the optional stage/executor wiring while retaining additive compiled
   plan fields; existing snapshot generation remains valid.
3. No schema downgrade or stored-data rewrite is required.
4. Any staged but unpromoted job artifact is private and safe to delete.

## Open risks

| Risk | Severity | Owner / mitigation | Target |
|---|---|---|---|
| Complex multi-event plans use the bounded staged path rather than the optimized direct path | P2 | Add journey allocation on typed arrays and benchmark complete scenarios | Phase 4/8 |
| Application is unauthenticated and jobs are in-memory | P1 if network-exposed; outside accepted local scope | Keep isolated; complete durable/authenticated pilot boundary | Phase 8 |
| Live container connector suites were not run locally | P2 | Run opt-in connector matrix before pilot | Phase 8 |
| Frontend bundle remains about 2.05 MiB | P2 | Code-split and remeasure in workflow/scale phases | Phase 7/8 |

No unresolved P0/P1 correctness, privacy, security, or data-loss defect exists
within the declared local/isolated Phase-3 boundary.

## Exit-criteria attestation

- **Pass — accepted plans generate zero temporal violations.**
- **Pass — stable logical rows and governed timestamps are batch invariant.**
- **Pass — relational/profile behavior and no-rule artifacts remain compatible.**
- **Pass — representative temporal overhead is below 25%.**
- **Pass — state is admitted, bounded, spillable, and cleaned up.**
- **Pass — missing anchors, hard quality failures, cancellation, and impossible
  constraints cannot publish output.**
- **Pass — complete static/unit/integration/migration/compatibility and
  retry-free browser gates pass.**
