# Phase 1 Execution Evidence — Versioned Generation Specification

- **Phase:** 1
- **Agent/owner:** Codex / product owner review pending
- **Branch/base commit:** `more_features` / `f6b9f159c2b6e44a599edbac91902e4e158c1a96`
- **Started:** 2026-08-11
- **Completed:** 2026-08-11
- **Result:** pass

## Scope delivered

Phase 1 adds the specification lifecycle and compiler input only. Temporal and
journey generation, preview, Lakehouse publication, and new canvas controls
remain disabled and deferred to their assigned phases.

| Requirement | Implementation | Test/evidence |
|---|---|---|
| `P1-01` | Frozen, extra-forbid Pydantic v2 domain in `backend/app/generation/specs/domain.py`; closed enums and discriminated temporal/delay/output unions; `schema_version=1` | `tests/generation/specs/test_domain.py` covers every temporal and delay variant, finite probability, occurrence bounds, representation, unknown fields, and schema version |
| `P1-02` | Alembic `0002_generation_specs`; mutable draft identity plus append-only versions with normalized payload, frozen compiled plan, engine/audit references, UTC timestamps, and unique version/content constraints | Five migration tests plus API/database uniqueness tests; disposable round trip reached head twice |
| `P1-03` | Pure canonical normal form and SHA-256 functions in `canonical.py`; semantic list ordering is explicit | Hypothesis metamorphic tests, meaningful-order negative test, fixed golden hash, and two fresh Python subprocesses produce the same hash |
| `P1-04` | No published update/delete endpoints or repository methods; ORM update/delete guards; clone creates a draft in one transaction | API `405`, ORM update/delete rejection, clone lifecycle, and audit-failure rollback tests |
| `P1-05` | Pure compiler over immutable metadata snapshots with frozen persisted `GenerationPlan`, stable diagnostics, deterministic heap-based topology, resolution/limit checks | Compiler fixtures cover missing references/fields, representation, temporal contradictions, graph cycles, bounded self-transition, probability overflow, randomized DAGs/cycles, stable diagnostic order |
| `P1-06` | Credential-free adapter in `compatibility.py`; existing synthesis endpoint compiles an ephemeral relational plan only when the Phase 1 flag is on | Adapter secrecy/semantics tests and API regression prove `202`, unchanged submission, and zero draft/version rows |
| `P1-07` | Twelve environment-configurable limits for canonical payload, strings, collections, graph, duration, and occurrence | Compiler multi-limit test plus API `413`; capacity benchmark exercises the 50-dataset/200-relationship defaults |

Lifecycle code is separated into `api`, `schemas`, `services`, `repositories`,
and ORM modules. Services own transaction boundaries and audit events;
repositories never commit. Create and clone support `Idempotency-Key` with
stable replay and `409` conflict behavior. Draft replacement uses an expected
revision and optional ETag.

## Pre-check evidence

1. Phase 0 evidence was read and remained passing. The worktree contained the
   user's uncommitted Phase 0/specification work; it was preserved.
2. Existing Pydantic aliases, CRUD/audit transactions, `/spec`,
   `SynthesisRequest`, frontend API use, current three-table cap, job status,
   and migration adoption path were inspected before integration.
3. Compatibility fixtures captured current request fields, table order,
   relationship preservation, output rows, seed, response/status fields, and
   the absence of persisted generation specs.
4. Configured product defaults are 1 MiB canonical payload, 50 datasets, 200
   relationships, 100 event definitions, 200 temporal constraints, and 200
   transitions. Additional bounded defaults cover strings, outputs, graph
   nodes/edges, duration, and occurrences.
5. Phase 1 remained behind `GENERATION_SPECS_ENABLED=false`; the other four
   future capability flags also remained false.

## Automated checks

Final consolidated check:

```text
make ci
PASS
- locked backend sync: 76 packages resolved; 72 installed packages audited
- clean frontend install: 337 packages audited, 0 vulnerabilities
- backend: 501 passed, 88 skipped, 276 warnings in 24.64 seconds
- frontend unit: 1 file / 4 tests passed
- Ruff check and format: pass, 150 Python files
- mypy: 150 source files, no issues
- frontend ESLint: pass
- frontend TypeScript/Vite build: pass, 1,917 modules
```

The 88 skips are the repository's explicit Docker-backed Postgres, MySQL, and
MongoDB integration cases. Phase 1 does not alter connector execution. The
SQLite/API compatibility path, pure connector-neutral adapter, existing
generation suites, and all datasource secrecy tests passed.

Focused Phase 1 checks on the final schema:

```text
uv run pytest tests/test_generation_specs_api.py tests/test_migrations.py -q
15 passed

uv run mypy --strict app/models/generation_spec.py \
  app/services/generation_specs.py app/schemas/generation_spec.py \
  app/api/generation_specs.py
Success: no issues found

uv run pytest tests/generation/specs -q
domain, canonical/property, compatibility, and compiler/property tests pass
```

Browser regression after the final migration shape:

```text
make test:e2e
29 passed, 2 skipped in 54.3 seconds; exit 0
```

The two skips are the explicitly opted-in live Postgres/MySQL browser flows.
All local canvas, source, relationship, synthesis-configuration, and synthesis
panel workflows passed.

Disposable migration verification:

```text
alembic upgrade head
0002_generation_specs (head)
alembic downgrade 0001_current_schema
alembic upgrade head
0002_generation_specs (head)
```

`tests/test_migrations.py` additionally proves Phase 1 downgrade preserves all
projected Phase 0 semantic rows and verifies the compiled-plan column and both
unique constraints.

OpenAPI tests verify every lifecycle route, strict request/domain schemas, and
the documented create example. API tests cover `200`, `201`, `404`, `405`,
`409`, `413`, and `422` with stable safe error bodies.

## Manual/product checks

| Scenario | Observed result | Acceptance |
|---|---|---|
| Call specification routes with the flag off | Route returns the same non-enumerating `404` envelope | Pass |
| Create, list, read, validate, publish, exact-read, and clone a relational spec | Complete lifecycle succeeds; normalized content/hash and frozen plan round-trip | Pass |
| Replay create/clone with an idempotency key | Same stable draft is returned; changed content returns `409` | Pass |
| Submit a stale revision or ETag | No write occurs; current revision/ETag conflict is returned | Pass |
| Attempt published update/delete through HTTP and ORM | HTTP has no route; ORM guard rejects both operations | Pass |
| Enable the compiler for an existing synthesis request | Existing job remains `202`/queued, executor inputs are unchanged, and no spec rows are created | Pass |

No Phase 1 UI was required or added, so screenshots provide no evidence beyond
the API and browser assertions and were not retained.

## Performance and resource evidence

The metadata-only benchmark is reproducible with:

```text
uv run pytest tests/benchmarks/test_generation_spec_compiler.py -q -s
```

Environment: macOS arm64, Python 3.12.7. The workload uses synthetic metadata,
50 datasets, 200 acyclic relationships, no source rows, and 100 complete
compile operations. Peak RSS is process-wide `ru_maxrss`, not incremental
compiler allocation.

| Canonical payload | Iterations | Elapsed | Throughput | Peak process RSS |
|---:|---:|---:|---:|---:|
| 21,755 bytes | 100 | 0.159865 s | 625.53 compiles/s | 160,104,448 bytes |

Every result was valid and all 100 plans had one identical spec hash. The test
has a conservative five-second guard. Stable topology is documented as
`O((V + E) log V)` because the heap provides deterministic lexicographic
tie-breaking; validation and reference passes are linear apart from explicit
canonical/stable sorting.

## Compatibility

- **API:** Existing synthesis request, `202` response, status fields, download,
  three-table cap, and pipeline behavior are unchanged. New routes are hidden
  behind a false-by-default server flag. New endpoint schemas reject extras.
- **Persisted data:** `0002_generation_specs` is additive. Legacy adoption
  creates only baseline tables before Alembic applies the new revision. Existing
  semantic records are unchanged. Published rows include the exact frozen plan
  and are append-only through normal application boundaries.
- **Generated artifacts:** The compatibility compiler neither executes nor
  persists and does not alter the existing engine inputs or output. Phase 0
  fixed-seed generation baselines still pass in final CI.
- **UI:** No new control or journey meaning was added to existing relational
  edges. Existing browser workflows remain green.

## Security and privacy review

- The feature is unreachable by default and does not broaden network exposure.
- The strict specification has no credential, source-row, executable-code,
  arbitrary-path, or inline-destination-secret field.
- Compatibility tests place sentinel credential/database/schema/sink values in
  the old request and prove none occur in the translated specification.
- Canonical payloads, frozen plans, audit changes, API errors, documentation,
  and evidence contain metadata/opaque IDs only. Technical exceptions are not
  returned by new routes.
- Payload, string, collection, graph, duration, and occurrence limits are
  enforced before publication; canonical oversize input returns `413`.
- Existing datasource encryption/secrecy tests pass. npm reports zero known
  vulnerabilities in the audited graph.

The application remains unauthenticated and restricted to local/isolated
development. Phase 1 does not claim shared-service or production readiness.

## Rollback

1. Set `GENERATION_SPECS_ENABLED=false` (the default). This hides all new
   routes and bypasses compatibility compilation while leaving the current
   generator operational.
2. Production application rollback leaves the additive tables in place. Older
   code ignores them; a later Phase 1 redeploy can read the drafts, versions,
   and frozen plans.
3. On a disposable database, downgrade from `0002_generation_specs` to
   `0001_current_schema`; only the two Phase 1 tables are removed. The tested
   re-upgrade returns to head and all Phase 0 semantic rows remain equal.
4. Do not downgrade a populated production database merely to disable the
   feature, because that would intentionally discard Phase 1 drafts/versions.

## Open risks

| Risk | Severity | Owner / mitigation | Target |
|---|---|---|---|
| Application still has no authentication and uses an in-memory job store | P1 if network-exposed; outside the accepted local/isolated boundary | Platform owner must keep deployment isolated and complete the existing hardening plan before any shared pilot | Phase 8 / production hardening |
| Live Docker connector integration tests and two live connector browser flows were not run locally | P2 for this connector-neutral phase | Run repository container targets and `RUN_CONNECTOR_E2E=1` in integration CI/pre-pilot | Phase 8 |
| 276 inherited TestClient/naive-UTC warnings remain, primarily in legacy models | P2 | Continue the hardening backlog; new generation-spec API timestamps normalize to aware UTC | Hardening program |
| Frontend output bundle remains about 2.05 MiB and triggers Vite's size warning | P2 | Measure and split during the UI/scale phases | Phase 7/8 |
| Privileged direct SQL can bypass ORM immutability guards | P2 under the current single-process SQLite boundary | Restrict DB credentials; add dialect-specific append-only policy/triggers before a shared metadata service | Pre-pilot hardening |

No unresolved P0/P1 correctness, privacy, security, or data-loss defect exists
within the declared local/isolated Phase 1 boundary.

## Exit-criteria attestation

- **Pass — A draft can be created, validated, published, read by exact version,
  and cloned through API tests.** The complete lifecycle test also verifies the
  persisted frozen plan, timestamps, audit actions, and normalized content.
- **Pass — Published content cannot be mutated through API, service, or ORM
  repository methods.** No mutating route/repository operation exists; HTTP
  and ORM update/delete tests pass, and database uniqueness is enforced.
- **Pass — Same semantic spec always has the same canonical hash across repeated
  processes.** Metamorphic/property, golden, and fresh-subprocess tests pass.
- **Pass — Current relational jobs still work with flags disabled and through
  the compatibility compiler when enabled.** Both paths pass; the enabled path
  creates no draft or version and leaves execution unchanged.
- **Pass — Type, lint, migration, full test, OpenAPI, and size-limit checks
  pass.** Final CI, focused strict mypy, migration round trip, OpenAPI contract,
  `413`, capacity benchmark, and browser regression are recorded above.
- **Pass — No generation behavior changes in this phase.** The compiled plan is
  validation/persistence input only; existing engine stages and artifacts are
  untouched and Phase 0 golden baselines pass.
