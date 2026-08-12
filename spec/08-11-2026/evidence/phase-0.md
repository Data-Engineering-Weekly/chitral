# Phase 0 Execution Evidence — Baseline and Safe Foundation

- **Phase:** 0
- **Agent/owner:** Codex / product owner review pending
- **Branch/base commit:** `more_features` / `f6b9f159c2b6e44a599edbac91902e4e158c1a96`
- **Started:** 2026-08-11
- **Completed:** 2026-08-11
- **Result:** pass

## Scope delivered

Only Phase 0 was implemented. Versioned generation specifications, temporal
rules, journey transitions, preview, and Lakehouse publication remain deferred
to their PRD phases and remain inaccessible.

| Requirement | Implementation | Test/evidence |
|---|---|---|
| `P0-01` | Repeatable fixed-seed baselines in `backend/tests/benchmarks/`; hermetic frontend unit and E2E harness | Two independent benchmark runs below; full test results below |
| `P0-02` | `mypy` dependency/config in `backend/pyproject.toml`; strict overrides for new contracts and future specs/temporal/journey/output packages; CI target | `uv run mypy app tests`: 129 files, no issues |
| `P0-03` | Alembic config, explicit baseline revision, startup adoption/upgrade path, and migration documentation | Four fresh/adoption/idempotency/round-trip tests; populated backup preserves all projected rows |
| `P0-04` | Five server settings in `app/core/config.py`, all default `false` | Three flag tests cover defaults, environment parsing, and request-payload isolation |
| `P0-05` | Dependency-light typed `PlanCompiler`, `GenerationStage`, `CancellationSignal`, and `OutputDestination` protocols | Strict mypy and Ruff pass; current engine/output behavior is not refactored |
| `P0-06` | ADR-001 through ADR-004 under `docs/architecture/` | Accepted decision records cover separate graphs, immutable specs, determinism/resource bounds, and Lakehouse-first output |
| `P0-07` | Sanitized `profile-v1` engine version on the job/status contract | Synthetic API status test; field is additive and optional for old job objects |

Baseline-gate repairs were also required: the Postgres connector's inherited
Ruff violations were corrected; Vitest was isolated from Playwright; the
missing canvas source-filter module received unit coverage; relationship E2E
locators received stable test IDs; live database E2E tests now require an
explicit opt-in; and Playwright now uses a seeded `.e2e-chitral.db` rather
than the developer metadata database. A post-check also exposed and fixed a
real edit-modal hydration race that could overwrite fields added before the
metadata request completed.

## Pre-check evidence

1. The worktree was not clean. The temporal/journey PRD documents and active
   feature work were uncommitted. They were understood and preserved. The
   branch was `more_features` at base commit
   `f6b9f159c2b6e44a599edbac91902e4e158c1a96`.
2. The current job store, artifact writer, relational graph, profile engine,
   SQLite sink, schemas/models, startup database path, and synthetic APIs were
   inspected before adding seams.
3. Initial checks established these inherited results:
   - backend: 449 passed, 88 skipped, 203 warnings in 23.84 seconds;
   - backend Ruff: failed on unused imports/newline issues in the Postgres
     connector;
   - frontend lint: passed;
   - frontend unit command: failed because Vitest collected Playwright specs;
   - frontend build: failed because `src/lib/canvasSourceFilter` was missing;
   - Playwright: 23 passed and 8 failed because the SQLite fixture was absent,
     live Postgres/MySQL cases were unconditionally selected, relationship
     locators depended on global select order, and synthesis tests shared
     mutable developer metadata.
4. The existing `ProfileSynthesizer` was executed twice at the same fixed seed.
   Both the one-table and maximum-supported three-table jobs produced identical
   canonical logical hashes; exact values are in the performance table.
5. Performance captured rows, wall time, throughput, process peak RSS, and
   logical output bytes for synthetic fixtures only.
6. A populated pre-Alembic SQLite fixture containing a data source, dataset,
   field, relationship, metric, and audit row was copied as a backup and then
   adopted/upgraded. Projected semantic rows were byte/value-equal before and
   after migration. Additive columns/defaults and the revision stamp were also
   verified.

## Automated checks

```text
make ci
PASS
- uv dependency sync: 75 backend packages resolved/audited
- npm clean install: 337 packages audited, 0 vulnerabilities
- backend tests: 455 passed, 88 skipped, 203 warnings in 19.91 seconds
- frontend unit: 4 passed
- Ruff check/format: pass, 129 files formatted
- frontend ESLint: pass
- mypy: 129 source files, no issues
- frontend TypeScript/Vite build: pass, 1,917 modules
```

The complete final-tree backend suite was also run independently before the
final CI gate:

```text
cd backend && source .venv/bin/activate && uv run pytest
455 passed, 88 skipped, 203 warnings in 17.83 seconds
```

The 88 skips are existing Docker-backed Postgres, MySQL, and MongoDB integration
tests. This phase did not change connector behavior; they require the explicit
repository integration environment and remain a pre-pilot gate.

```text
cd frontend && npm run test:unit
1 file / 4 tests passed

make test:e2e
29 passed, 2 skipped in 52.9 seconds; no retries or flaky tests
```

The two browser skips are live Postgres/MySQL workflows and are explicitly
enabled with `RUN_CONNECTOR_E2E=1` after `make test-db-up`. All local SQLite,
canvas, relationship, synthesis-configuration, and synthesis-panel workflows
passed. An intermediate audited-lockfile run reported two tests as flaky and
showed that asynchronous modal hydration could overwrite newly added fields.
After disabling the form until hydration completes, the affected spec passed
4/4 and the final complete suite passed without a retry.

```text
cd backend && uv run alembic current && uv run alembic history
0001_current_schema (head)
<base> -> 0001_current_schema (head)

cd frontend && npm audit --omit=dev --audit-level=high
Initial: 2 high production-graph vulnerabilities (PostCSS/Nanoid)
npm audit fix + clean install: 0 vulnerabilities
```

## Manual/product checks

| Scenario | Observed result | Acceptance |
|---|---|---|
| Start with a fresh E2E metadata DB | Startup applies `0001_current_schema`; seeded marketing canvas is available | Pass |
| Start with a populated pre-Alembic backup | All semantic records remain equal; missing additive columns are null/defaulted safely | Pass |
| Submit capability-looking fields in an existing synthesis payload | Fields are not part of the parsed request and do not mutate server settings | Pass |
| Poll an existing profile-engine job | Response includes additive `engine_version: profile-v1` | Pass |
| Inspect UI/API reachability | No spec, temporal, journey, preview, or Lakehouse endpoint/control was added | Pass |

No screenshots contain additional evidence beyond the automated Playwright
assertions, so no screenshots were retained.

## Performance and resource evidence

Environment: macOS 26.5.1, arm64, Python 3.12.7, locked backend dependencies.
Peak RSS is process-wide `ru_maxrss`, not incremental engine allocation.
Logical output bytes use deep DataFrame memory size; this baseline exercises the
existing in-memory `generate()` compatibility path and therefore creates zero
artifact files.

| Run | Tables / rows | Wall time | Throughput | Peak RSS | Logical output | Logical hash |
|---|---:|---:|---:|---:|---:|---|
| 1 | 1 / 20,000 | 0.033654 s | 594,291.83 rows/s | 160,628,736 B | 969,022 B | `b53f691280adf8e69ae5aa7f632dbc8875014bf62388a189488b6a148cdc0401` |
| 2 | 1 / 20,000 | 0.012144 s | 1,646,915.21 rows/s | 161,218,560 B | 969,022 B | `b53f691280adf8e69ae5aa7f632dbc8875014bf62388a189488b6a148cdc0401` |
| 1 | 3 / 100,000 | 0.051828 s | 1,929,443.46 rows/s | 203,276,288 B | 5,100,418 B | `25359778fe8cbd0e62be6be3148d43bf9621a04ad44bef3b9163e165855d2dc4` |
| 2 | 3 / 100,000 | 0.049137 s | 2,035,126.28 rows/s | 202,752,000 B | 5,100,418 B | `25359778fe8cbd0e62be6be3148d43bf9621a04ad44bef3b9163e165855d2dc4` |

The benchmark asserts both exact hashes, PK uniqueness, and FK integrity.
Timing variance is expected at this duration; these numbers are comparison
baselines, not hardware-independent service-level objectives.

## Compatibility

- **API:** `engine_version` is an additive optional response field. Existing
  request models and output/download behavior are unchanged.
- **Persisted data:** Fresh databases are created by Alembic. Existing SQLite
  metadata is adopted without deleting/replacing tables or rows. The baseline
  version table is additive.
- **Generated artifacts:** Existing fixed-seed logical rows match the recorded
  compatibility hashes. No output format changed.
- **UI:** No Phase 1+ controls were added. Test IDs do not affect behavior or
  accessibility. The canvas source-filter repair restores the already imported
  UI contract.

## Security and privacy review

- All five future capabilities are server-controlled and default disabled.
- Capability names in an existing request payload are ignored and cannot
  change server settings.
- Benchmarks and the E2E source database contain synthetic fixture data only.
- Evidence includes no credentials, connector URIs with secrets, or generated
  source samples.
- The Playwright backend uses an isolated metadata DB and an explicit public
  test-only Fernet key; it no longer mutates the developer metadata DB.
- The locked frontend dependency graph reports zero known npm vulnerabilities
  after the audited update.
- Existing datasource secrecy/encryption tests remain green.

The application remains unauthenticated and appropriate only for local/isolated
development. This phase did not broaden network exposure or claim production
readiness.

## Rollback

1. Keep all five capability settings false (their default). No new endpoint or
   engine stage is reachable.
2. Deploying the previous application code can leave the additive
   `alembic_version` table in place; existing semantic tables and the generator
   remain readable. Do not downgrade a populated database to `base`, because
   the baseline downgrade intentionally drops managed tables and is only for a
   disposable test environment.
3. The tested disposable rollback is `head -> base -> head`; it leaves no
   partially migrated schema.
4. The optional response field and typed protocols can remain without runtime
   behavior. Removing them is not required to restore the old generator.

## Open risks

| Risk | Severity | Owner / mitigation | Target |
|---|---|---|---|
| Service has no authentication and an in-memory job store | P1 if network-exposed; accepted for local-only use | Platform owner must keep it isolated; durable/authenticated execution remains mandatory before production | Phase 8 / hardening program |
| 88 Docker-backed backend integration tests and 2 live connector browser flows were not run locally | P2 for this connector-neutral phase | Run `make test-db-up` plus connector targets and `RUN_CONNECTOR_E2E=1` in integration CI/pre-pilot | Phase 8/pre-pilot |
| 203 inherited UTC/deprecation warnings remain | P2 | Replace naive `utcnow` model defaults and update TestClient dependency in hardening work | Hardening backlog |
| Frontend output bundle is about 2.05 MiB (620.68 KiB gzip) and triggers Vite's 500 KiB warning | P2 | Measure startup/interaction impact and code-split before production UI gate | Phase 7/8 |
| Legacy adoption repair is intentionally SQLite-specific | P2 | Production metadata databases start from Alembic; add dialect-specific legacy adoption only if a real legacy non-SQLite deployment exists | Before such migration |

No unresolved P0/P1 correctness, privacy, security, or data-loss defect exists
within the declared local/isolated Phase 0 deployment boundary.

## Exit-criteria attestation

- **Pass — `make ci` passes; E2E passes when available in the environment.**
  CI passed; local browser workflows passed and live container workflows are
  explicitly recorded as skipped.
- **Pass — Migration evidence proves no record loss or mutation of existing
  semantic data.** The populated backup comparison covers data sources,
  datasets, fields, relationships, metrics, and audit records.
- **Pass — No new endpoint or UI control is reachable while flags are
  disabled.** No Phase 1+ route or control exists; all five flags default false.
- **Pass — Baseline performance and deterministic hashes are stored in Phase 0
  evidence.** Both workloads, two runs, exact hashes, resource metrics, and
  logical output sizes are above.
- **Pass — ADRs are accepted and later phase package boundaries are clear.**
  ADR-001 through ADR-004 and `backend/ARCHITECTURE.md` define the boundaries.
- **Pass — Rollback disables all new flags and leaves the existing generator
  operational.** Flags are false by default, engine behavior/output is
  unchanged, and rollback compatibility is documented/tested.
