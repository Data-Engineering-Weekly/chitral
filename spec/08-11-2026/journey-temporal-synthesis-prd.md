# Product Requirements: Temporal and Journey-Aware Synthetic Data

- **Product:** Chitral (repository and current UI/API may still use the Chitral name)
- **Document date:** 2026-08-11
- **Status:** Implementation-ready PRD
- **Primary delivery:** Lakehouse-first, relationship- and time-consistent synthetic tables
- **Secondary delivery:** Kafka projection is explicitly deferred
- **Engineering standard:** [Mandatory engineering and agent standard](engineering-and-agent-standard.md)

## 1. Executive decision

Chitral will add temporal and customer-journey synthesis before completing the entire production-hardening program. The implementation must still establish the minimal typed, versioned, deterministic, cancellable, privacy-safe foundation that this feature needs. Full multi-tenant production hardening remains a later release gate.

This is not a replacement for Chitral's relationship-aware generation. It is an optional semantic overlay:

```text
Existing table profiles + relational graph
                    +
Optional event definitions + temporal/journey edges
                    ↓
          One immutable generation plan
                    ↓
Relationship-valid and temporally valid table batches
                    ↓
        Lakehouse/artifact publication
```

Relational edges answer “which records are connected?” Journey edges answer “which events may follow, when, and how often?” These meanings must remain separate in persistence, APIs, validation, engine code, and the canvas.

## 2. Current-state constraints

The implementation begins from these observed repository facts:

- `ProfileSynthesizer` is the only engine and generates bounded PyArrow/Parquet batches.
- Stable seeded RNG namespaces already exist in `app/generation/rng.py`.
- `app/generation/graph.py` orders relational parents before children but currently falls back when cycles are detected.
- Dataset `synthesis_config` supports intra-table ordering rules, discriminator selection, and composite uniqueness.
- Relationship metadata supports join keys, constraint column pairs, fan-out, correlated fan-out, and parent-conditioned child profiles.
- Synthesis requests are capped at three tables and jobs are held in an in-memory `JobStore`.
- Outputs are downloadable artifacts plus one optional saved database sink.
- Metadata persistence uses SQLAlchemy with SQLite and `create_all`; a formal migration mechanism is absent.
- The service is local/single-user and unauthenticated. This program must not represent it as production-ready before the final gate.

Agents must verify these assumptions during Phase 0 because code may evolve after this document.

## 3. Product problem

Chitral can reproduce table shapes and relationships but cannot express or guarantee that related business events occur in a valid temporal sequence. A synthetically generated click may predate its impression; an order may predate account creation; conversion volume may not follow a declared transition rate; and related events have no stable correlation/session identity.

Organizations need synthetic datasets that are useful for analytics, Lakehouse pipeline validation, attribution testing, model development, and downstream data-contract testing without copying source identifiers or source rows.

## 4. Users and jobs to be done

### Primary users

- **Data engineer:** produces coherent non-production Lakehouse tables for pipeline and transformation testing.
- **Analytics engineer:** validates funnels, attribution SQL, sessionization, and time-window logic.
- **QA/platform engineer:** reproduces edge conditions at controlled volume and seed.
- **Data scientist:** obtains statistically plausible, internally consistent training/development datasets.
- **Privacy/data steward:** reviews generation inputs, previews, policy outcomes, and publication manifests.

### User stories

- As a data engineer, I can mark existing fact tables as events and identify actor, event-time, and correlation columns.
- As an analytics engineer, I can define that a click follows an impression within a bounded delay and that only a configured fraction of impressions click.
- As a user with no journey need, I can continue generating relational snapshots without configuring event semantics.
- As a reviewer, I can preview a bounded deterministic sample and see all relational, temporal, and statistical violations before publication.
- As an operator, I can reproduce a job from an immutable spec version, seed, profile version, and engine version.
- As a Lakehouse consumer, I receive an atomic table bundle and manifest with schemas, counts, checksums, partitions, quality, and provenance.

## 5. Goals, non-goals, and success measures

### Goals

`G-01` Preserve all current supported relational behavior and backward-compatible snapshot generation.

`G-02` Support `relational_snapshot`, `temporal_dataset`, and `journey_scenario` modes through one normalized plan and engine pipeline.

`G-03` Model event semantics separately from relational edges.

`G-04` Guarantee configured referential, uniqueness, ordering, and temporal constraints by construction where possible and verify them independently.

`G-05` Support deterministic transitions, delay distributions, correlation keys, branches, and termination without arbitrary code execution.

`G-06` Provide a bounded preview and machine-readable quality report before a full run.

`G-07` Publish generated tables through a Lakehouse-capable, policy-controlled output contract.

`G-08` Keep memory, concurrency, destination scope, logs, and artifacts bounded and auditable.

### Non-goals for this program

- Inferring business journeys automatically from foreign keys alone.
- Natural-language or LLM-generated journey rules.
- Arbitrary Python/Jinja/shell extensions.
- Kafka streaming, schema-registry integration, or exactly-once streaming delivery.
- Real-time wall-clock traffic pacing.
- Production multi-tenancy, public exposure, or broad self-service connector egress.
- A general BPMN/process-mining product.
- Exact emulation of every source-row sequence or copying source identifiers.
- Support for cyclic journey state machines in the MVP. Explicit self-repetition is supported only through bounded occurrence rules.

### Program success measures

| Measure | Target at Phase 8 |
|---|---|
| Referential-integrity violations | 0 in all accepted fixtures and pilots |
| Configured temporal-order violations | 0 |
| PK/composite uniqueness violations | 0 |
| Deterministic rerun | Identical canonical logical-row hashes for the same inputs |
| Transition-rate fidelity | Within the specified statistical tolerance |
| Preview isolation | No destination writes; hard sample/resource caps |
| Backward compatibility | Existing snapshot API/E2E tests pass unchanged or through documented compatibility translation |
| Peak-memory growth | Bounded by batch plus declared state; meets Phase 8 benchmark budget |
| Publication integrity | Manifest and checksums match all published parts; no partially visible accepted run |
| Source-data leakage | 0 seeded canary/source identifier matches outside explicitly approved aggregates |

## 6. Product concepts and normative semantics

### 6.1 Generation modes

| Mode | Meaning | Required configuration |
|---|---|---|
| `relational_snapshot` | Existing relationship-aware table generation | Selected tables, profiles, relationship policy |
| `temporal_dataset` | Snapshot plus event roles and temporal constraints | At least one event definition; temporal constraints optional |
| `journey_scenario` | Temporal dataset plus transition selection and delays | At least two event definitions and one transition |

Mode is explicit. The compiler must not infer `journey_scenario` merely because event-like table or column names exist.

### 6.2 Versioned `GenerationSpec`

A generation specification is edited as a draft and published as an immutable version. Executions and previews freeze or reference exactly one normalized version.

Required top-level semantics:

```yaml
schema_version: 1
name: campaign-engagement
mode: journey_scenario
profile_ref:
  id: profile-id
  version: profile-version
datasets: []
relationship_policy:
  preserve: true
event_definitions: []
temporal_constraints: []
transitions: []
outputs: []
seed_policy:
  explicit_seed: 983241
privacy_policy_ref: example-standard-v3
```

The normalized specification must contain no credentials, source rows, inline destination secrets, executable code, or unrestricted expressions.

### 6.3 Event definition

An event definition maps an existing dataset or discriminator value to semantics. It does not duplicate the physical table schema.

Required fields:

| Field | Meaning |
|---|---|
| `id` | Stable spec-local identifier |
| `dataset_id` | Existing selected dataset |
| `name` | Stable event name unique within the spec |
| `timestamp_column` | Timestamp/datetime field in the dataset |
| `actor` | Dataset/key mapping identifying the synthetic entity performing/receiving the event |
| `correlation_columns` | Zero or more columns such as session, campaign, request, or transaction ID |
| `discriminator` | Optional column/value mapping for a consolidated event table |
| `occurrence` | Bounded minimum/maximum occurrences per eligible predecessor/entity |

The MVP supports both table-per-event and discriminator-in-one-table models. An event definition must resolve to exactly one representation.

### 6.4 Temporal constraint

A temporal constraint relates two resolved timestamps or an event timestamp and an entity attribute.

Supported Phase-3 rule types:

- `not_before`: target timestamp is greater than or equal to anchor plus minimum delay.
- `not_after`: target timestamp is less than or equal to anchor plus maximum delay.
- `within`: target is between inclusive minimum/maximum delay from anchor.
- `same_or_after`: shorthand for non-negative delay.

All bounds are inclusive and internally normalized to integer milliseconds. Each rule declares null behavior: `reject`, `propagate_null`, or `skip_when_anchor_null`. Default is `reject` for required journey timestamps.

Contradictory bounds are compile errors. Constraints cannot silently clamp values outside the requested overall date range; the compiler must prove an intersection exists or reject the spec.

### 6.5 Transition

A transition selects which eligible predecessor occurrences generate successor occurrences and determines their delay.

Required fields:

| Field | Meaning |
|---|---|
| `id` | Stable spec-local identifier |
| `from_event_id` / `to_event_id` | Directed journey edge |
| `probability` | Finite decimal in `[0, 1]` applied to eligible predecessor occurrences |
| `delay_distribution` | Constant, uniform, empirical quantiles, or lognormal with bounded min/max |
| `occurrence` | Bounded successor count, default 0 or 1 per predecessor |
| `correlation_policy` | Which actor/correlation keys are inherited, regenerated, or prohibited |

For MVP branching, each outbound transition is evaluated by a stable independent RNG stream unless the transition group is declared `exclusive`. For an exclusive group, probabilities must sum to at most 1; the remainder means termination/no successor. This rule must be explicit in the schema and quality report.

The journey graph must be acyclic in Phase 4. A self-transition is allowed only when `max_occurrences` is present and within the configured cap; it compiles to a bounded expansion, not a runtime loop.

### 6.6 Generation plan

The compiler produces a frozen, internal `GenerationPlan` containing:

- normalized spec hash and schema version;
- resolved immutable dataset/field/profile references;
- relational topological order or explicit cycle strategy;
- event definitions and temporal dependency order;
- transition allocation and delay samplers;
- deterministic RNG namespaces;
- row-count and memory estimates;
- output plan and collision/partition policy;
- warnings and blocking validation errors.

Execution uses the plan only. It must not reread mutable canvas metadata or draft specifications mid-job.

### 6.7 Output semantics

The logical result is a set of generated tables plus a manifest. Lakehouse is a materialization choice, not a separate synthesis engine.

The manifest includes:

- spec/profile/policy/engine versions and spec hash;
- effective seed;
- logical and physical table names;
- schemas and partition columns;
- row/byte/part counts and checksums;
- relationship/temporal/journey quality results;
- publication state and timestamps;
- sanitized warnings.

## 7. End-to-end functional requirements

### Specification and lifecycle

`FR-001` Users can create, validate, update, clone, publish, list, and read generation specifications.

`FR-002` Only drafts can change. Publishing produces an immutable monotonically versioned record and canonical content hash.

`FR-003` Existing `/api/synthetic/generate` requests remain supported by translating them to an ephemeral `relational_snapshot` plan until a separately approved removal.

`FR-004` Unknown schema/rule versions and unknown fields are rejected safely.

### Mapping and validation

`FR-010` Users can map table-per-event and discriminator-table event definitions to existing datasets/fields.

`FR-011` Users can define actor, timestamp, correlation, occurrence, temporal, and transition semantics without executable expressions.

`FR-012` The compiler rejects dangling columns/datasets, invalid types, contradictory time rules, ambiguous event representations, unsupported cycles, unbounded repetition, and invalid probability groups.

`FR-013` Relational and journey edges remain independently editable and independently visible.

### Generation

`FR-020` All three generation modes execute through one staged pipeline.

`FR-021` Existing PK/FK, fan-out, cross-table conditioning, uniqueness, JSON, and ordering behavior remains intact.

`FR-022` Temporal values satisfy every accepted temporal constraint, including across generation batches.

`FR-023` Journey transitions and delays are deterministic and meet declared statistical acceptance thresholds.

`FR-024` Actor and inherited correlation keys remain consistent across related events.

`FR-025` A failure, cancellation, or retry cannot publish a partial accepted output.

### Preview and quality

`FR-030` Preview validates and generates a deterministic bounded sample without writing to configured destinations.

`FR-031` Preview returns plan estimates, samples, timestamp histograms, rule coverage, and blocking/warning diagnostics.

`FR-032` Full execution independently verifies relational, uniqueness, temporal, transition, delay, row-count, and privacy contracts.

`FR-033` Blocking quality/privacy failures prevent publication.

### Output

`FR-040` Outputs implement a common plan/stage/validate/publish/abort contract.

`FR-041` The initial supported output remains a downloadable Parquet bundle; one deployment-selected Lakehouse table format/destination is added in Phase 6.

`FR-042` Output identifiers and destinations are policy validated; arbitrary paths/URIs are rejected.

`FR-043` Retry is idempotent and manifests identify exactly what became visible.

`FR-044` Runtime code, persisted schemas, APIs, configuration keys, fixtures,
and default identifiers remain organization-neutral. Deployment-specific names,
policies, endpoints, and evidence are supplied through registered configuration
and must not require a fork of the open-source implementation.

### UX

`FR-050` Users can switch the canvas among relational, temporal/journey, and combined views.

`FR-051` Users can configure and validate event nodes and journey edges through accessible typed forms.

`FR-052` Users can preview, execute, follow stage progress, inspect quality, and locate accepted output.

## 8. Proposed API contract

Phase implementations may adjust path naming only through an API design review; semantics and status behavior are normative.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/generation-specs` | Create a draft |
| `GET` | `/api/generation-specs` | Paginated list |
| `GET` | `/api/generation-specs/{id}/versions/{version}` | Read exact version |
| `PUT` | `/api/generation-specs/{id}/draft` | Replace draft with optimistic version check |
| `POST` | `/api/generation-specs/{id}/validate` | Compile draft without generation |
| `POST` | `/api/generation-specs/{id}/publish` | Validate and freeze next version |
| `POST` | `/api/generation-specs/{id}/versions/{version}/preview` | Bounded, no-output preview |
| `POST` | `/api/generation-specs/{id}/versions/{version}/executions` | Start full execution |
| `GET` | `/api/generation-executions/{job_id}` | Status, stages, diagnostics |
| `POST` | `/api/generation-executions/{job_id}/cancel` | Authorized/idempotent cancellation |
| `GET` | `/api/generation-executions/{job_id}/manifest` | Accepted manifest or state |

New error bodies use:

```json
{
  "code": "TEMPORAL_CONSTRAINT_CONTRADICTION",
  "message": "The configured delay window cannot fit in the selected date range.",
  "path": "temporal_constraints[2]",
  "details": {}
}
```

`details` contains only non-sensitive structured metadata. Validation responses return all safely reportable independent errors in deterministic path order.

### 8.1 Target code organization

This layout is the expected ownership boundary, not a requirement to create empty modules. Agents may adjust names through an ADR, but they must preserve dependency direction and separation of concerns.

```text
backend/app/
├── models/
│   ├── generation_spec.py       # ORM persistence only
│   └── generation_execution.py  # durable execution records when Phase 8 lands
├── schemas/
│   ├── generation_spec.py       # API request/response schemas
│   └── generation_execution.py
├── api/
│   ├── generation_specs.py      # short request handlers
│   └── generation_executions.py
├── services/
│   ├── generation_specs.py      # transactions/lifecycle/audit
│   └── generation_executions.py
└── generation/
    ├── specs/
    │   ├── domain.py             # strict domain models and enums
    │   ├── canonical.py          # pure normalization/hash
    │   ├── diagnostics.py        # stable typed errors/warnings
    │   ├── compiler.py           # pure spec → plan compilation
    │   └── compatibility.py      # current request translation/readers
    ├── temporal/
    │   ├── intervals.py          # interval propagation/intersection
    │   ├── sampling.py           # bounded deterministic samplers
    │   ├── stage.py              # batch stage integration
    │   └── quality.py            # temporal collectors
    ├── journey/
    │   ├── transitions.py        # independent/exclusive allocation
    │   ├── delays.py
    │   ├── correlation.py
    │   └── quality.py
    └── outputs/
        ├── base.py               # adapter Protocol and values
        ├── parquet.py            # reference adapter
        ├── manifest.py
        └── lakehouse/            # only the selected implementation

frontend/src/
├── api/generationSpecs.ts
├── types/generationSpec.ts
├── stores/generationSpecStore.ts
└── components/journey/
    ├── EventDefinitionPanel.tsx
    ├── JourneyEdge.tsx
    ├── TransitionPanel.tsx
    ├── PreviewPanel.tsx
    └── QualityReport.tsx
```

Pure domain/compiler modules may import Pydantic and lightweight standard-library/domain values but must not import FastAPI, SQLAlchemy sessions, React/UI concepts, connector clients, or output SDKs. API and persistence layers depend on the domain/compiler, never the reverse.

## 9. Phase execution plan

Each phase inherits every rule in [the engineering standard](engineering-and-agent-standard.md). Agents must copy phase exit criteria into their evidence file.

---

## Phase 0 — Baseline and safe foundation

### Outcome

Create a reproducible baseline and the minimal architectural seams required to add a versioned compiler and engine without expanding current deployment exposure.

### Requirements

- `P0-01` Record current backend, frontend, E2E, determinism, and representative generation performance baselines.
- `P0-02` Add and configure mypy for all new journey modules and selected touched seams; do not require an unrelated whole-repository typing rewrite.
- `P0-03` Establish a migration framework compatible with current SQLite development and future SQLAlchemy-supported production metadata databases.
- `P0-04` Introduce disabled-by-default feature flags for generation specs, temporal generation, journey generation, preview, and Lakehouse publication.
- `P0-05` Define typed protocols for compiler, generation stage, cancellation/deadline signal, and output destination without changing existing output behavior.
- `P0-06` Capture architecture decisions for separate relational/journey edges, immutable specs, deterministic rules, and Lakehouse-first delivery.
- `P0-07` Add a sanitized engine/version identifier to planning/execution contracts.

### Pre-check

1. Confirm clean/understood worktree and current branch/commit.
2. Read the current job, artifact, graph, engine, sink, schema, model, and API implementations.
3. Run `uv run pytest`, backend Ruff checks, frontend lint/unit/build, and current E2E suite.
4. Run a fixed-seed existing relational job twice and record artifact/logical hash behavior.
5. Benchmark at least one one-table and one maximum-supported multi-table job, recording rows, wall time, throughput, peak RSS, and output size.
6. Identify current schema initialization behavior and prove a backup copy of a test metadata database can be upgraded without data loss.

### Implementation instructions

1. Add the migration dependency and configuration through `uv`; include an initial stamped baseline that represents current tables without recreating or deleting them.
2. Add migration tests for a fresh database and an existing fixture database containing datasets, fields, relationships, data sources, and audit records.
3. Add `mypy` configuration to `backend/pyproject.toml` and type-check new package roots, initially expected under `app/generation/specs`, `app/generation/temporal`, and `app/generation/outputs`.
4. Define protocols/value objects in dependency-light modules. Do not refactor the entire engine in this phase.
5. Add configuration flags with safe false defaults and cover environment parsing.
6. Write ADRs under `docs/architecture/` for the four decisions in `P0-06`.
7. Add benchmark fixtures/scripts under tests or a documented benchmark location; they must use synthetic fixtures only.

### Tests and checks

- Existing full backend/frontend/E2E baseline stays green.
- Migration: empty DB upgrade, populated-current DB stamp/upgrade, repeated upgrade idempotency, and supported downgrade/compatibility check.
- Feature flags default false and cannot be enabled by request payload.
- Protocol/type modules pass strict mypy.
- Existing fixed-seed logical output remains unchanged unless an intentional version bump is documented.

### Post-check and exit criteria

- `make ci` passes; E2E passes when available in the environment.
- Migration evidence proves no record loss or mutation of existing semantic data.
- No new endpoint or UI control is reachable while flags are disabled.
- Baseline performance and deterministic hashes are stored in Phase 0 evidence.
- ADRs are accepted and later phase package boundaries are clear.
- Rollback disables all new flags and leaves the existing generator operational.

---

## Phase 1 — Versioned generation specification

### Outcome

Deliver a typed draft/publish/read lifecycle and deterministic compiler input without temporal generation behavior.

### Requirements

- `P1-01` Implement strict Pydantic v2 models for every normative concept in Sections 6.1–6.6, versioned with `schema_version=1`.
- `P1-02` Persist draft and immutable published versions with unique `(spec_id, version)` and content hash constraints.
- `P1-03` Canonicalization produces identical bytes/hash for semantically equivalent specs.
- `P1-04` Published versions cannot be updated or deleted through normal APIs; cloning creates a draft.
- `P1-05` Compiler resolves datasets/fields/relationships/profile references into a frozen plan or deterministic structured errors.
- `P1-06` Existing synthesis requests compile to an ephemeral relational plan without persisted side effects.
- `P1-07` Enforce payload, collection, string, graph-node/edge, and duration limits from configuration.

### Pre-check

1. Phase 0 evidence and exit criteria pass.
2. Inspect current Pydantic alias conventions, CRUD transaction/audit behavior, legacy `/spec`, and frontend API types.
3. Enumerate all current `SynthesisRequest` behaviors and create compatibility fixtures before modifying translation paths.
4. Confirm product limits: use conservative configurable defaults if no platform limit is supplied—50 datasets, 200 relationships, 100 event definitions, 200 temporal rules, 200 transitions, and 1 MiB canonical spec payload.

### Persistence contract

At minimum persist:

- stable spec ID and name;
- integer version and lifecycle state;
- draft revision/ETag for optimistic concurrency;
- `schema_version` and normalized JSON payload;
- SHA-256 content hash;
- engine compatibility version;
- created/updated/published timestamps in UTC;
- audit event references.

Published payload and hash are immutable. Do not store credentials or source rows.

### Implementation instructions

1. Create domain models independent of ORM models. Use closed enums and discriminated unions for rule/distribution variants.
2. Configure new request schemas to reject extra fields.
3. Implement canonicalization as a pure function with explicit sorting semantics. Preserve list order where it is meaningful, such as exclusive transition evaluation order only if the schema defines it; otherwise sort by stable ID.
4. Implement validation/compilation as pure stages returning typed diagnostics. Do not couple the compiler to FastAPI or SQLAlchemy sessions.
5. Add repository/service/API layers with transactions and optimistic draft revision checks.
6. Add the API endpoints from Section 8 needed for create/list/read/update/validate/publish/clone.
7. Implement the current request compatibility translator and regression tests. The legacy endpoint remains limited to current table caps until later phases intentionally lift them.
8. Add migrations, OpenAPI examples, audit events, and documentation.

### Tests and checks

- Boundary/property tests for every rule variant, finite numeric validation, UTC normalization, collection limits, and unknown fields.
- Canonicalization metamorphic tests: mapping insertion order and non-semantic list order do not change hash.
- Persistence tests: concurrent draft conflict, unique versions, immutable publish, clone, rollback compatibility.
- Compiler tests: missing dataset/field/profile, invalid event representation, cycles, contradictory rules, and deterministic diagnostic order.
- API tests for `201/200/404/409/413/422` and safe error bodies.
- Compatibility tests prove current snapshot request/results and status fields remain supported.

### Post-check and exit criteria

- A draft can be created, validated, published, read by exact version, and cloned through API tests.
- Published content cannot be mutated through API, service, or ORM repository methods.
- Same semantic spec always has the same canonical hash across repeated processes.
- Current relational jobs still work with flags disabled and through the compatibility compiler when enabled.
- Type, lint, migration, full test, OpenAPI, and size-limit checks pass.
- No generation behavior changes in this phase.

---

## Phase 2 — Event and temporal mapping

### Outcome

Allow existing datasets to be annotated as events and connected with separate temporal/journey edges, with complete semantic validation but no full journey execution.

### Requirements

- `P2-01` Support table-per-event and discriminator-table event definitions.
- `P2-02` Validate actor keys through existing relational paths and selected-table scope.
- `P2-03` Validate timestamp types, discriminator column/value compatibility, correlation columns, and occurrence bounds.
- `P2-04` Support the temporal rule types and null policies in Section 6.4.
- `P2-05` Persist mapping only inside versioned generation specs; do not add journey meaning to `Relationship` rows.
- `P2-06` Return a compiled dependency view containing relational and temporal edge types separately.
- `P2-07` Detect contradictory constraints and unsupported temporal cycles before generation.

### Pre-check

1. Phase 1 passes and a published relational spec can be compiled.
2. Build synthetic fixtures for both representations:
   - `customers`, `impressions`, `clicks`, `conversions` as separate tables;
   - one `events` table with `event_type` discriminator.
3. Enumerate connector type strings that represent timestamp/date values and define normalization behavior without accepting arbitrary strings.
4. Confirm relational direction and join-column resolution for every fixture.

### Implementation instructions

1. Add typed `EventDefinition`, actor mapping, discriminator, correlation, occurrence, anchor, and temporal constraint models.
2. Add a semantic symbol table that resolves spec-local IDs to immutable datasets/fields and reports every independent error in stable order.
3. Compile relational and temporal graphs separately, then produce a combined dependency plan. Duplicate physical rows must not be implied merely by multiple semantic event definitions over a discriminator table.
4. Use iterative graph algorithms. Reject temporal cycles; do not use the existing relational graph's fallback-to-original-order behavior.
5. Calculate feasible timestamp intervals by propagating bounds. Reject empty intersections and unbounded rules that violate configured maximum horizon.
6. Return warnings when a timestamp distribution cannot be profiled and a documented fallback will be needed in Phase 3.
7. Add read-only API representations for compiled nodes/edges/diagnostics to support Phase 7.

### Tests and checks

- Valid and invalid table-per-event/discriminator fixtures.
- Actor-key tests for direct FK, compound mappings, missing path, and ambiguous path.
- Type tests for timestamp/date/timezone, discriminator, and correlation columns.
- Temporal rule boundary tests, null-policy tests, contradictory interval tests, long-chain propagation, and cycle tests.
- Property tests generate random DAGs/rules and assert deterministic `O(V+E)` validation behavior within configured sizes.
- Serialization/round-trip compatibility fixtures for all new schema variants.

### Post-check and exit criteria

- Both reference models compile to separate relational/temporal dependency views.
- Invalid mappings cannot be published.
- No existing relationship row or API changes meaning.
- A 50-node/200-edge maximum-sized validation fixture completes within the recorded local budget and without recursion errors.
- Full tests, mypy, lint, migration compatibility, and API contract checks pass.
- Feature remains non-executable unless the later engine flag is enabled.

---

## Phase 3 — Temporal dataset engine

### Outcome

Generate relationship-valid tables whose timestamp values satisfy configured intra- and cross-table temporal constraints, without transition probabilities.

### Requirements

- `P3-01` Execute `temporal_dataset` plans using the current profile engine for base columns and a typed temporal stage for governed timestamp columns.
- `P3-02` Preserve deterministic output across repeated runs and generation batch sizes.
- `P3-03` Enforce feasible timestamp intervals by construction and independently count violations.
- `P3-04` Preserve existing FK fan-out, conditioning, uniqueness, JSON, and non-governed timestamp fidelity.
- `P3-05` Support anchors in parent/entity tables and predecessor event tables across batches.
- `P3-06` Bound retained anchor/key state and spill or partition according to the compiled plan.
- `P3-07` Fail before publication if required anchors are unavailable; no silent unconstrained fallback.

### Pre-check

1. Phase 2 compiles all temporal fixtures.
2. Record current engine batch interfaces, key-domain lifetime, topological ordering, collector behavior, and Parquet writer boundaries.
3. Add golden source profiles and expected invariants before engine changes.
4. Define performance baseline at 1 million rows across at least four tables for the test environment; if hardware cannot run it in normal CI, mark it `slow` and retain a smaller release-blocking equivalent.

### Algorithm contract

1. Generate stable entity/parent keys first.
2. Generate anchor timestamps using approved source-profile or configured range distributions.
3. Select/link child rows using existing relational logic.
4. For each governed timestamp, derive its feasible interval from the linked anchor and all applicable constraints.
5. Sample deterministically inside that interval using the configured/profile distribution projected into the interval.
6. Record independent streaming collectors for every constraint.

When multiple constraints apply, use interval intersection. Do not sequentially clamp in rule order because that makes output order-dependent.

### Implementation instructions

1. Add a temporal stage behind the typed stage protocol; avoid embedding rule-specific branching throughout `engine.py`.
2. Extend stable RNG namespace derivation with rule/anchor IDs and global row or parent-key identity, not local batch offset alone.
3. Represent timestamps vectorially as UTC integer units for comparisons/sampling and convert at serialization boundaries.
4. Maintain only required anchor arrays/key-index structures. Document and enforce maximum state estimates during admission.
5. Add checkpoint/cancellation boundaries around every table and batch. If durable jobs are not yet available, implement the interface and safe cleanup while documenting the Phase-8 runtime limitation.
6. Extend quality collectors with per-rule evaluated/skipped/violated counts and min/max/quantile observed delay.
7. Preserve the exact `relational_snapshot` code path when no temporal rules exist; add a regression/golden assertion.

### Tests and checks

- Unit tests for interval intersection, timezone normalization, all null policies, and bound inclusivity.
- Golden tests for account-before-order, customer-before-impression, impression-before-click, and bounded delays.
- Batch-boundary invariance tests at different batch sizes.
- Multi-parent/compound-key anchor tests and missing-parent failures.
- Zero-row, single-row, all-null, DST-boundary, leap-day, min/max datetime, and impossible-window cases.
- Quality collector intentionally receives corrupted batches and must block publication.
- Performance test records rows/second and peak RSS; memory must not grow linearly with event-row count beyond declared key/anchor state.

### Post-check and exit criteria

- Accepted fixtures have zero relational, uniqueness, ordering, and temporal violations.
- Repeated runs and supported batch-size variations produce identical canonical logical rows.
- Existing relational golden tests remain unchanged.
- The representative performance job is no more than 25% slower than baseline absent an approved exception with profiling evidence; peak RSS stays within the compiled estimate plus 20%.
- Cancellation leaves no published artifact and cleanup is verified.
- Full static, unit, integration, migration, and compatibility checks pass.

---

## Phase 4 — Journey scenario engine

### Outcome

Generate deterministic event transitions, occurrence counts, bounded delays, and inherited actor/correlation values on top of the temporal engine.

### Requirements

- `P4-01` Support independent and exclusive transition groups.
- `P4-02` Support constant, uniform, empirical-quantile, and bounded-lognormal delay distributions.
- `P4-03` Support bounded 0/1 and bounded repeated successor occurrences.
- `P4-04` Inherit actor and declared correlation keys according to explicit policy.
- `P4-05` Support branching and termination in an acyclic journey graph.
- `P4-06` Support bounded self-repetition only; all other cycles are rejected.
- `P4-07` Transition results remain deterministic across batch size, scheduling, output adapter, and retry.
- `P4-08` Transition allocation and delay fidelity are independently measured.

### Pre-check

1. Phase 3 demonstrates zero temporal violations.
2. Product accepts the precise independent/exclusive semantics in Section 6.5.
3. Prepare accepted golden scenarios:
   - campaign engagement: impression → click → conversion;
   - communication: send → delivered → open or bounce → optional unsubscribe;
   - table-per-event and discriminator-table representations.
4. Prepare invalid scenarios for probability overflow, unsupported cycles, correlation mismatch, and unbounded repetition.

### Algorithm contract

- Eligibility is determined from generated predecessor occurrences and declared actor/correlation scope.
- Each predecessor has a stable logical occurrence ID derived from synthetic keys and occurrence ordinal.
- Independent transitions use independent RNG namespaces.
- Exclusive groups make one categorical draw over ordered stable transition IDs plus termination remainder.
- Repeated occurrence counts are bounded and drawn before delay values.
- Successor rows inherit declared keys first, then use the existing engine for remaining columns.
- Delay generation delegates to Phase 3 interval intersection so transition and explicit temporal constraints cannot conflict silently.

### Implementation instructions

1. Implement transition planning/allocation as pure vectorized components with frozen input/output types.
2. Avoid per-entity state-machine objects. Use arrays/tables of logical occurrence IDs and transition selections.
3. Add a stable event-row identity to internal plans/manifests; expose it only when mapped to an existing field or explicitly requested as a synthetic technical column.
4. Resolve collision behavior when multiple transitions target the same physical discriminator table; merge batches in stable timestamp/event-ID order only when an output requires ordering.
5. Reject configurations whose worst-case occurrence expansion exceeds admission limits.
6. Add safe diagnostic codes for termination counts, eligible counts, selected counts, and correlation propagation.
7. Do not add custom predicate languages in this phase. Eligibility conditions are limited to typed event existence, transition group, actor scope, and configured bounds.

### Tests and checks

- Exact deterministic golden hashes for both accepted scenarios.
- Probability 0 and 1, exclusive sum 0/1/<1/>1, independent branching, and termination tests.
- Delay parameter and distribution tests, including finite/bounded output and quantile tolerance.
- Correlation inheritance tests for actor, campaign, session, and regenerated keys.
- Bounded repetition tests at 0, 1, maximum, and maximum+1 rejection.
- Statistical transition-rate tests use the tolerance in the engineering standard.
- Batch/scheduling/output independence tests compare canonical logical hashes.
- Worst-case expansion admission test rejects before allocating/generated work.

### Post-check and exit criteria

- Both golden scenarios meet zero integrity/time violations and transition/delay thresholds.
- Same inputs yield identical event membership, IDs, timestamps, and payload logical rows across repeated runs.
- Memory is bounded by batch plus admitted state and documented at representative scale.
- Invalid/cyclic/unbounded scenarios fail compilation, not mid-generation.
- Existing snapshot and temporal modes remain green.
- Feature can be disabled independently without making published specs unreadable.

---

## Phase 5 — Preview and quality gates

### Outcome

Provide a safe, deterministic preflight and make quality/privacy results publication gates.

### Requirements

- `P5-01` Preview performs full compilation and generates bounded representative output with no destination side effects.
- `P5-02` Default preview cap is 100 logical rows per physical table, hard maximum 500, 10 MiB response/artifact, and 30-second execution deadline; all configurable downward.
- `P5-03` Preview returns sanitized sample rows, projected counts/bytes/state, timestamp histograms, transition summaries, and diagnostics.
- `P5-04` Quality reports include schema, rows, uniqueness, FK/orphans, ordering, temporal rules, transitions, delay distributions, correlation, and privacy checks.
- `P5-05` Blocking failures prevent output publication; warnings are explicit and policy classified.
- `P5-06` Preview and full execution use the same compiler and generation components, differing only by an explicit preview plan/caps and output sink.

### Pre-check

1. Phase 4 golden scenarios and collectors pass.
2. Define privacy redaction/classification behavior for preview columns; direct identifiers must be synthetic and secret/authentication fields prohibited.
3. Define blocking versus warning policy codes and stable quality-report schema.
4. Prepare intentionally corrupted test generators/adapters that inject each violation independently.

### Implementation instructions

1. Add a preview endpoint/status model that cannot accept or invoke configured outputs.
2. Compile a preview plan with stable sampling across tables while preserving enough parents/anchors to demonstrate selected relationships and transitions.
3. Return sample rows only after privacy policy evaluation and apply response byte/row caps after serialization measurement.
4. Add timestamp histograms with explicit UTC bins and bounded bin counts; do not return high-cardinality raw series.
5. Implement a composable quality gate registry with typed results: code, severity, subject, evaluated count, violation count, metric, threshold, and safe message.
6. Ensure output publication consumes a signed/frozen accepted quality result from the same execution, not a client assertion.
7. Add quality-report schema version and manifest embedding.

### Tests and checks

- Preview produces no calls to output adapters under success, validation failure, timeout, or cancellation.
- Cap tests cover rows, bytes, duration, graph size, and diagnostic count.
- Stable preview seed/spec gives stable samples and summaries.
- Each injected integrity/temporal/journey/privacy violation maps to the expected blocking code.
- Warning-only case publishes; blocking case does not stage/publish.
- Response/log/evidence scanning confirms no source canary, credential, or unredacted connector URI.
- OpenAPI and frontend-ready contract fixtures are generated/checked.

### Post-check and exit criteria

- Product can preview the campaign-engagement scenario and understand projected volume, samples, timestamp distribution, transition rates, and warnings.
- Preview cannot write externally by construction and test proof.
- Corrupted outputs fail the correct gate before publication.
- Preview remains within hard resource caps and deadline.
- Quality report is complete, versioned, deterministic, and embedded in accepted execution artifacts.
- All prior-mode compatibility and engineering checks pass.

---

## Phase 6 — Lakehouse-first output contract

### Outcome

Publish accepted relational/temporal/journey table bundles atomically through a common output adapter, retaining downloadable Parquet as the reference implementation.

### Requirements

- `P6-01` Implement `plan`, `stage_batch`, `finalize_stage`, `validate`, `publish`, and `abort` adapter semantics.
- `P6-02` Preserve the current downloadable Parquet bundle through the adapter contract.
- `P6-03` Add one Lakehouse adapter selected by the product architecture: Delta Lake, Iceberg, or an established equivalent. Do not implement multiple formats speculatively.
- `P6-04` Support explicit create/append/replace-snapshot policy, schema compatibility, partition planning, and collision validation. Lakehouse `create` is disabled by default and is enabled only by server-owned registration for a catalog/version with passing atomic multi-table-create evidence.
- `P6-05` Publish an immutable manifest only after all tables and quality gates pass.
- `P6-06` Make retries idempotent and failure/cancellation non-visible or recoverable through the destination's documented commit protocol.
- `P6-07` Bound part count and prevent small-file explosion.
- `P6-08` Destination IDs and namespace/table mappings are registered and policy validated.

### Pre-check

1. Phase 5 quality gates pass and are callable before publication.
2. Product architecture explicitly selects the Lakehouse catalog/table format, object store, credentials model, commit protocol, and development integration-test environment. Deployment-specific endpoints and identities remain external registration. If the architecture is unavailable, complete only the reference adapter and mark `P6-03` blocked; do not invent the standard.
3. Confirm schema evolution, partition, naming, overwrite, rollback, retention, and cost requirements with the platform owner.
4. Create an isolated destination fixture and cleanup ownership. Never test against production namespaces.

### Implementation instructions

1. Define a typed adapter `Protocol`; keep vendor SDK types inside the adapter package.
2. Make output planning pure and return estimated parts/bytes, normalized identifiers, schema actions, and collision policy before staging.
3. Write job-scoped temporary objects/tables. Validate row counts, schemas, checksums, and quality before commit.
4. Use opaque physical paths and connector-native identifier APIs; never compose paths/SQL from unchecked display names.
5. Record per-table state and make `abort` idempotent. Retried publication of the same job/spec/manifest cannot duplicate accepted data.
6. Choose partition columns from explicit spec policy or approved defaults such as bounded event date; reject high-cardinality partition requests.
7. Target meaningful part sizes configured for the selected Lakehouse (default planning target 128–512 MiB); compact or coalesce boundedly rather than emitting one file per generation batch.
8. Keep Kafka out of the output registry for this program.

### Tests and checks

- Reference adapter golden manifests and repeat-download compatibility.
- Adapter contract tests reused by every implementation.
- Failure injection before/during/after each stage and publish boundary.
- Idempotent retry, cancellation, timeout, cleanup, and orphan-reconciliation tests.
- Schema-add/type-change/drop, partition, identifier fuzzing, collision, and permission-denial tests.
- Integration tests verify existing-table row/snapshot visibility only after acceptance, manifest consistency afterward, and fail-closed behavior for absent-table create when the catalog lacks proven atomic-create capability.
- Scale test validates part-size/file-count budget and streaming memory.

### Post-check and exit criteria

- One accepted journey job publishes all selected tables plus a matching manifest in the isolated Lakehouse using an enabled policy. An absent-table create job is rejected during planning unless the registered catalog has passing atomic-create evidence.
- No injected failure exposes a partially accepted table bundle; recovery behavior is documented for destination limitations.
- Retry creates no duplicate logical rows or manifests.
- Downloadable Parquet behavior remains compatible.
- Output plan, metrics, logs, and errors contain no secrets or raw source values.
- Project maintainers approve the portable adapter contract and integration evidence. Each production adopter separately approves its registered catalog, IAM, retention, and operational policy before enabling Lakehouse publication.

---

## Phase 7 — Canvas and workflow UX

### Outcome

Deliver an accessible end-to-end UI for draft mapping, validation, preview, execution, and quality inspection without making journey configuration mandatory.

### Requirements

- `P7-01` Add `Relational`, `Journey`, and `Combined` canvas views.
- `P7-02` Display relational and journey edges with distinct shape/icon/text semantics, not color alone.
- `P7-03` Configure event definitions, actors, timestamps, discriminator mapping, correlations, occurrences, temporal rules, transitions, probabilities, and delays through typed forms.
- `P7-04` Save drafts with conflict handling; validate and publish exact versions.
- `P7-05` Preview samples, histograms, plan estimates, and diagnostics.
- `P7-06` Start and cancel jobs and show stage/quality/publication results.
- `P7-07` Existing relational-only canvas and synthesis workflow remain usable.

### Pre-check

1. Backend contracts for Phases 1–6 are stable and captured as frontend fixtures/types.
2. Audit current React Flow state, autosave behavior, relationship dialog, synthesis panel, toast/error patterns, and E2E helpers.
3. Product/design approves wireframes for view switching, event node badges, journey edge, editor panel, preview, and quality report.
4. Define behavior for stale drafts, deleted/renamed dataset fields, validation errors, slow preview, cancellation, and destination failure.

### Implementation instructions

1. Centralize a typed generation-spec API client and domain store. Server-published versions are immutable UI objects.
2. Keep journey edges out of existing relationship persistence/autosave payloads. Canvas renderers may share geometry but not domain mutation handlers.
3. Use backend-provided compiled graph/diagnostics as authority; client validation improves responsiveness but cannot authorize publish/run.
4. Debounce draft saves with revision/ETag and resolve `409` through explicit reload/clone behavior, never last-write-wins.
5. Virtualize or memoize graph/list components as needed; measure a 50-node/200-edge canvas interaction.
6. Make all forms keyboard reachable and error summaries focusable. Add labels/descriptions for probability/delay semantics.
7. Hide disabled features by server capability, not only build-time UI flags.
8. Preserve existing workflow through regression coverage.

### Required Playwright journeys

1. Create a relational-only spec and run the existing workflow.
2. Map separate impression/click/conversion tables, add transitions, resolve validation errors, publish, preview, execute, and inspect accepted output.
3. Map a discriminator event table and preview it.
4. Attempt an invalid cycle/probability/time rule and confirm publish is blocked with field-linked diagnostics.
5. Simulate stale draft conflict and recover without silent overwrite.
6. Cancel an execution and verify unpublished status.
7. Exercise keyboard-only mapping/edit/preview flow for core controls.

### Tests and checks

- Unit tests cover form reducers, client-side narrowing, graph-view selectors, conflict recovery, and diagnostic-to-field mapping.
- Component tests cover loading, empty, error, disabled-capability, stale-draft, and accepted-quality states.
- The seven Playwright journeys above run against a real backend and isolated disposable metadata/artifact storage.
- Accessibility checks cover accessible names, focus order, focus trapping/restoration, keyboard edge selection, error announcements, and 200% zoom.
- Frontend performance instrumentation records render/interaction timing for the maximum Phase-2 graph fixture.
- `npm run lint`, `npm run test:unit`, `npm run build`, `make test:e2e`, and affected backend contract tests pass.

### Post-check and exit criteria

- All required Playwright journeys pass against real backend behavior, with no network mocks for the primary happy path.
- Existing canvas/context-menu/connector/synthesis E2E tests remain green.
- Frontend lint, unit, TypeScript build, accessibility checks, and responsive/manual checks pass.
- A 50-node/200-edge combined view meets the agreed interaction budget and does not rerender the entire graph on a single field edit.
- Journey functionality is discoverable but optional; relational-only users see no forced configuration.
- Product accepts the complete campaign-engagement workflow.

---

## Phase 8 — Scale validation and controlled pilot

### Outcome

Prove the feature at representative adopter scale and close the minimum operational/security gaps required for an isolated, allowlisted pilot. This is not automatic approval for broad production use.

### Requirements

- `P8-01` Remove or explicitly govern the current three-table cap through compiled resource admission rather than an unbounded limit.
- `P8-02` Persist execution state sufficiently to report/reconcile jobs across process failure; use the approved queue/worker boundary when available.
- `P8-03` Enforce cancellation, deadlines, CPU/memory/disk/output/concurrency quotas, and destination allowlists.
- `P8-04` Add structured metrics/traces/logs with privacy-safe dimensions and stage timings.
- `P8-05` Run security/privacy/fault/scale suites and two adopter-domain pilots.
- `P8-06` Produce operator and user runbooks, known limits, rollback switches, and ownership.
- `P8-07` Obtain product, data platform, privacy, security, and SRE sign-off for the stated pilot boundary.

### Pre-check

1. All Phase 0–7 evidence is complete with no unresolved P0/P1 correctness/privacy/security defect.
2. Define pilot users, environment, datasets/profiles, destinations, maximum scale, retention, support owner, success metrics, and emergency disable path.
3. Establish synthetic/approved test corpus and source canaries.
4. Capture baseline throughput/resource results for relational, temporal, and journey modes.
5. Confirm identity/authorization boundary supplied by the isolated environment; the unauthenticated service must not be generally reachable.

### Scale and reliability matrix

At minimum exercise:

| Dimension | Required cases |
|---|---|
| Graph | 1, 10, and 50 tables; sparse and dense accepted relationships |
| Volume | 10K, 1M, and pilot-representative rows/events; larger scheduled test if required |
| Shape | Wide rows, high-cardinality keys, composite keys, JSON, multiple event branches |
| Time | Long horizons, narrow windows, timezone inputs, skewed delay distributions |
| Failure | API/worker restart, connector timeout, disk/object-store failure, publish failure, cancellation |
| Concurrency | Multiple jobs, tenant/project fairness boundary where available, destination throttling |
| Compatibility | Existing snapshot API, old published spec fixtures, migration from pre-program DB |

### Implementation instructions

1. Replace static table-count admission with compiler estimates and configured hard caps. Retain a conservative emergency cap.
2. Persist execution snapshots, state transitions, stage attempts, cancellation, manifest pointer, and sanitized diagnostics. State transitions use compare-and-set/transactions.
3. Separate API and generation execution when the approved runtime exists. Do not scale the in-memory `JobStore` by merely increasing web workers.
4. Instrument plan/queue/profile/generate/quality/stage/publish durations, rows/bytes, violations, retries, cancellation, and resource saturation.
5. Add reconciliation for stuck jobs and staged/unpublished artifacts.
6. Run profiling and optimize only measured hot paths; preserve deterministic logical output and quality thresholds.
7. Document exact pilot restrictions and keep Kafka, arbitrary scripting, and public/multi-tenant self-service disabled.

### Tests and checks

- Run the entire scale/reliability matrix with immutable scenario/spec fixtures and retained aggregate results.
- Run full backend, connector integration, frontend unit/build/lint, and Playwright suites from a clean environment.
- Run migration upgrade from a pre-program database fixture and verify all original semantic records and current snapshot workflows.
- Run source-canary/privacy, log-redaction, identifier/path fuzzing, destination-allowlist, and authorization-boundary tests.
- Run fault injection at every persisted stage transition and output commit boundary, followed by reconciliation/cleanup checks.
- Run concurrency/soak tests long enough to observe cleanup cycles and demonstrate bounded memory, disk, queue depth, open connections, and artifact count.
- Run deterministic replay across worker restart/retry and compare canonical logical hashes.
- Conduct documented product acceptance for both adopter pilot scenarios and an operator tabletop for cancellation, failure, and emergency disable.

### Post-check and exit criteria

- Two approved adopter scenarios complete end to end with all program success measures.
- No accepted run has integrity, temporal, uniqueness, or blocking privacy violations.
- Performance and resource envelopes are documented with capacity limits and admission behavior; no unbounded growth appears in soak tests.
- Process/failure injection demonstrates recoverable state and no partial accepted publication.
- Metrics and runbooks let an operator identify, cancel, reconcile, and clean a failed job without inspecting source data.
- Existing snapshot users remain compatible.
- All required owners sign the evidence document for the limited pilot scope.
- Broader production deployment remains blocked until the separate production-hardening plan's identity, tenancy, secrets, compliance, SRE, and disaster-recovery gates are complete.

## 10. Acceptance scenarios

### Scenario A — Temporal relational dataset

Tables: `customers`, `accounts`, `orders`, `transactions`.

Rules:

- account creation is on/after customer creation;
- orders occur on/after account creation;
- transactions occur within the order's valid window;
- existing PK/FK/fan-out and composite uniqueness remain valid.

Acceptance: zero violations, deterministic rerun, successful Parquet and Lakehouse publication.

### Scenario B — Campaign journey

Tables: `customers`, `campaigns`, `impressions`, `clicks`, `conversions`.

Rules:

- every event has a valid synthetic customer and campaign;
- click follows impression within 1 second–24 hours;
- conversion follows click within 0–7 days;
- click probability is 8%; conversion probability is 12% of clicks;
- actor/campaign/session correlation is preserved.

Acceptance: zero integrity/time violations; rates meet statistical tolerance; delay quantiles meet declared thresholds; deterministic output.

### Scenario C — Consolidated event table

Table: `customer_events` with discriminator `event_type` and values `send`, `delivery`, `open`, `bounce`, `unsubscribe`.

Rules:

- delivery or bounce is exclusive;
- open may follow delivery;
- unsubscribe may follow delivery or open;
- correlation key and actor are stable.

Acceptance: exclusive branches never coexist for the same send occurrence; all sequences/time bounds are valid; discriminator rows materialize without duplication.

## 11. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Relationships are mistaken for causal journeys | Separate models, edge types, compiler graphs, and UI views |
| Journey state causes memory growth | Vectorized allocation, admission estimates, bounded occurrence, partition/spill |
| Statistical tests are flaky | Deterministic seeds, defined tolerance formula, invariant-focused small tests |
| Temporal clamping distorts fidelity | Interval-intersection sampler plus reported delay/timestamp fidelity |
| Feature work entrenches in-memory jobs | Typed job/stage boundary in Phase 0; durable execution required for pilot |
| Lakehouse partial publication | Stage/validate/publish contract, manifest commit, failure injection |
| Source data leaks through preview/replay | Aggregate profiles, synthetic-only fixtures, privacy gates, no raw replay |
| Canvas becomes unusable | Optional overlay/views, separate edges, graph performance acceptance |
| Published specs become incompatible | Explicit schema/engine versions, immutable fixtures, compatibility readers |
| Scope expands to Kafka/scripts prematurely | Explicit non-goals and disabled capability registry |

## 12. Phase ownership, compatibility, and rollback

| Phase | Required gate reviewers | Compatibility promise | Rollback boundary |
|---|---|---|---|
| 0 | Backend lead, architecture | No behavior/API change | Disable flags; migration remains compatible with old readers |
| 1 | Backend lead, data architecture | Current synthesis API retained | Disable spec API; preserve immutable records for later readers |
| 2 | Product, data modeling, backend | Relationship semantics unchanged | Disable mapping flag; published specs remain readable |
| 3 | Generation owner, QA | Relational mode output unchanged | Disable temporal execution; retain plans/specs |
| 4 | Product, generation owner, QA | Snapshot/temporal modes unchanged | Disable journey execution; retain published specs |
| 5 | Privacy, product, QA | Full execution remains available only under approved gate policy | Disable preview separately; never bypass blocking full-run gates |
| 6 | Data platform, SRE, security | Parquet download retained | Disable Lakehouse destination; abort/reconcile staged output |
| 7 | Product/design/accessibility, frontend lead | Existing relational workflow retained | Hide capability using server flag; backend records remain intact |
| 8 | Product, platform, privacy, security, SRE | Pilot scope only | Emergency disable admission/output; reconcile running/staged jobs |

Rollback never means deleting published specifications, accepted manifests, audit records, or user metadata. It disables new execution/authoring paths and keeps versioned data readable. Any migration requiring destructive downgrade needs separate approval, backup verification, and a tested forward-recovery path.

## 13. Requirements traceability

| Functional requirement | Primary phase | Required proof |
|---|---|---|
| `FR-001`–`FR-004` | 1 | Lifecycle/API/canonicalization/compatibility tests |
| `FR-010`–`FR-013` | 2 and 7 | Compiler fixtures, graph contracts, UI E2E |
| `FR-020`–`FR-022` | 3 | Golden output, invariants, batch determinism |
| `FR-023`–`FR-024` | 4 | Journey goldens, statistical/delay/correlation tests |
| `FR-025` | 3, 6, and 8 | Cancellation/failure injection/atomic publication |
| `FR-030`–`FR-031` | 5 and 7 | Preview side-effect/cap tests and UI E2E |
| `FR-032`–`FR-033` | 5 | Corruption injection and publication-gate tests |
| `FR-040`–`FR-043` | 6 | Reusable adapter contract and Lakehouse integration tests |
| `FR-050`–`FR-052` | 7 | Component/accessibility/Playwright evidence |
| All goals and pilot measures | 8 | Scale matrix, two pilots, owner sign-offs |

Test names or markers should include the applicable requirement ID when practical. Every phase evidence file must map its `P<n>` requirements to concrete tests and artifacts; passing this summary table alone is not evidence.

## 14. Future extensions requiring a new PRD

- Kafka projection with schema registry, partition keys, delivery semantics, and dead-letter handling.
- Live wall-clock scheduling and traffic patterns.
- Conditional transitions using a reviewed safe expression language.
- Cyclic/long-running state machines and session lifecycle simulation.
- Automated journey suggestions from approved aggregate event profiles.
- Multi-tenant shared-service authoring and execution.
- Multiple Lakehouse implementations beyond the selected product standard.

None of these may be added opportunistically inside Phases 0–8.

## 15. Final agent handoff rule

An agent receiving a phase should be able to start with that phase's pre-check, implement only its numbered requirements, run its tests/post-check, and create its evidence document. If the agent cannot do so because an external product/platform choice is missing, it must mark the phase blocked with the exact decision required; it must not fabricate destination standards, security policy, statistical semantics, or migration history.
