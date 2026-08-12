# Engineering and Agent Execution Standard

This document is normative for every phase of the temporal and journey synthesis program. “Must” is release-blocking; “should” requires an explanation when not followed.

## 1. Agent operating protocol

### Before changing code

Every agent must:

1. Read `agents.md`, `backend/ARCHITECTURE.md`, this standard, and the assigned phase completely.
2. Run `git status --short` and preserve unrelated user changes.
3. Identify the last completed phase through `spec/08-11-2026/evidence/` and confirm its exit criteria.
4. Inspect the actual implementations and tests named by the phase; file paths in the PRD are intended starting points, not permission to ignore moved code.
5. Run the common baseline checks and record inherited failures before modifying anything.
6. State the phase scope and explicitly list deferred requirements. Do not silently implement later phases.

### While implementing

- Work in small, reviewable commits or change groups. Keep schema, engine, API, and UI responsibilities separated.
- Write or update tests with the behavior. A regression test must fail for the intended reason before the fix when practical.
- Preserve backward compatibility unless the phase explicitly authorizes a versioned break.
- Use additive migrations. Never drop or rewrite user data as an incidental implementation step.
- Do not weaken validation, lint, typing, privacy, resource limits, or test thresholds to make checks pass.
- Do not add arbitrary Python execution, `eval`, `exec`, dynamic imports from user input, shell execution, or unrestricted network destinations.
- If a requirement is ambiguous in a way that affects persisted data or output semantics, stop and request a decision.

### Before handing off

1. Run every phase post-check, not just tests near changed files.
2. Inspect `git diff --check`, `git diff --stat`, and the complete diff for accidental generated files, secrets, credentials, source samples, or unrelated formatting.
3. Update architecture/API/user documentation affected by the change.
4. Create the phase evidence document from the template.
5. Report skipped checks and why. A skipped mandatory check means the phase is not complete.

## 2. Common commands

Use repository-prescribed package managers only.

```bash
# Baseline and full backend suite
cd backend
source .venv/bin/activate
uv run pytest

# Backend static checks
uv run ruff check app tests
uv run ruff format --check app tests
uv run mypy app tests

# Frontend checks
cd ../frontend
npm run lint
npm run test:unit
npm run build

# End-to-end tests when a user workflow or API integration changes
cd ..
make test:e2e
```

Phase 0 adds `mypy`; until it lands, record `mypy: not configured (Phase 0 prerequisite)` instead of installing it outside `uv`.

Connector integration tests must use the targets in `agents.md`/`Makefile`. Do not use `pip install` or `python -m pytest`.

## 3. Python 3.12 standards

### Types

- New production functions and methods must have complete parameter and return annotations.
- New journey modules must pass strict mypy settings: `disallow_untyped_defs`, `no_implicit_optional`, `warn_return_any`, `warn_unused_ignores`, and `check_untyped_defs`.
- Prefer `dataclass(frozen=True, slots=True)` for immutable internal values, Pydantic v2 models at serialization/API boundaries, `Protocol` for adapters, `StrEnum`/`Literal` for closed vocabularies, and `NewType` where identifiers are otherwise easy to mix up.
- Do not use unbounded `dict[str, Any]` as a domain model. `Any` is allowed only at an external-library boundary and must be narrowed immediately.
- Use `collections.abc` types for public collection parameters when mutation is not required.
- Make optionality explicit. Do not use `None` to represent multiple business states.
- Exhaustively handle enum variants; an unknown version or rule type must fail validation rather than fall through.
- `# type: ignore` must include an error code and a comment explaining the library limitation.

### Domain and validation

- Use timezone-aware UTC `datetime`; reject or explicitly normalize naive datetimes at the API boundary.
- Store machine timestamps in UTC and retain an optional IANA timezone only as scenario metadata.
- Validate all dataset/column references against the selected immutable schema/profile version before execution.
- Validate probabilities as finite decimals in `[0, 1]`; reject NaN and infinity.
- Durations must be non-negative, bounded, and represented unambiguously in milliseconds internally.
- Canonical specifications must serialize deterministically: sorted semantic keys, stable list ordering where order is not meaningful, normalized enums, and no secrets.
- Use domain-specific exceptions with a safe user message and separately logged technical context. Never leak SQL, credentials, source values, or connector URIs.

### Determinism

- Every random draw must derive from the job seed and a stable namespace. Reuse `app.generation.rng.derive_rng`; never use module-global `random`, NumPy global state, wall-clock time, object hash order, or database row order.
- Namespace at least by engine version, specification hash, table/event definition, transition, column, and global batch/partition index.
- Parallelism, retry, preview, and output choice must not change generated logical rows for the same normalized spec, seed, engine version, and row counts.
- Determinism tests must compare canonical row/artifact hashes, not only summary statistics.

### Efficiency and bounded resources

- Generation must remain streaming and batch-oriented. Never materialize all generated rows or events in Python memory.
- Default to the existing 100,000-row generation batch unless benchmarks justify a different bounded value. Preview has a separate hard cap defined in the PRD.
- Prefer NumPy/PyArrow vectorized operations. Do not use Pandas `iterrows`, per-row Pydantic validation, or a Python object per generated row in a hot path.
- Compiler complexity should be `O(V + E)` for graph validation plus rule-validation costs explicitly documented. Detect cycles without recursive traversal that can overflow on large graphs.
- State retained across batches must be bounded by declared entity/key domains or a configured cap. Spill partitionable state to job-scoped storage when the bound would be exceeded.
- Queues, concurrent writes, retries, response sizes, logs, and preview samples must all have explicit limits.
- Add a benchmark before optimizing. Record wall time, rows/second, peak RSS, and artifact file count. A performance optimization may not weaken determinism or correctness.

### Concurrency and failure behavior

- API handlers validate, persist, enqueue, and return; they do not execute profile or generation workloads inline.
- Check cancellation/deadline signals between profiling, table/event batches, quality checks, output staging, and publication.
- Retries apply only to classified transient operations and must use bounded exponential backoff with jitter. Generation retries must be idempotent from checkpoints.
- Temporary output is job scoped. On failure/cancellation it remains unpublished and is cleaned up by compensation/retention logic.
- Do not catch `Exception` without either re-raising a typed error or recording sanitized diagnostics. Cleanup code may catch broadly only to preserve the original failure and must log safely.

## 4. Persistence and migration standards

- Phase 0 establishes a migration mechanism; all later schema changes use it. `Base.metadata.create_all()` is not a substitute for migration testing.
- Migrations must be additive through the controlled-pilot window. New columns are nullable or have safe server defaults until all readers understand them.
- Each migration requires upgrade-from-current, fresh-database, and rollback/compatibility tests.
- Immutable published specification versions are never updated in place. Edits create a new draft/version.
- Database constraints must enforce invariants that are not safely enforceable only in Python: uniqueness, foreign keys, version uniqueness, and valid ownership scope when tenancy arrives.
- JSON payloads must have an explicit `schema_version`, be validated on read, and be covered by compatibility fixtures.

## 5. API standards

- Pydantic request models default to rejecting unknown fields for new versioned endpoints.
- Return stable machine-readable error codes plus safe human-readable messages.
- Use `409` for version/state conflicts, `422` for invalid semantic specifications, `404` without resource-detail leakage, `413` for size limits, and `429` for admission/quotas.
- Mutating requests that may be retried must accept an idempotency key or use a naturally idempotent resource/version contract.
- List endpoints are paginated and deterministically ordered.
- Preview and execution endpoints reference a published specification version or freeze a draft into an immutable execution snapshot.
- Never return secret values. Destination configuration uses saved destination IDs and secret-manager references.
- Maintain OpenAPI examples and API compatibility tests for every added endpoint.

## 6. Frontend and accessibility standards

- TypeScript stays in strict mode. Do not use `any`; narrow `unknown` at boundaries.
- Centralize API types/client behavior. Do not duplicate backend enums as unrelated string literals across components.
- Journey and relational edges must be visually and semantically distinct, including text/icon cues that do not rely on color.
- Forms must be keyboard accessible, labeled, validation-linked, and usable at 200% zoom.
- Persist only confirmed server state. Optimistic updates must roll back on failure and surface an actionable message.
- Large graphs must avoid rerendering every node for a single panel edit; use memoized selectors and measure before/after interaction latency.
- Add unit tests for validation/state reducers and Playwright coverage for every phase-7 acceptance journey.

## 7. Test strategy

Every requirement needs at least one named automated test or a documented manual acceptance check where automation is genuinely impractical.

### Required layers

- **Schema/unit:** boundary values, enums, unknown fields, canonicalization, deterministic hashing.
- **Compiler/property:** valid plans, dangling references, cycles, contradictions, probability sums, randomized graph/rule inputs.
- **Engine:** deterministic golden fixtures, batch-boundary invariance, relational integrity, temporal order, journey counts/delays.
- **API:** status codes, idempotency, version conflicts, size limits, safe errors, backward compatibility.
- **Persistence:** migration upgrade/fresh/compatibility and immutable version enforcement.
- **Output integration:** staging, validation, atomic publish, idempotent retry, cleanup, schema/partition behavior.
- **Frontend:** reducers/components plus Playwright happy path and validation/error path.
- **Performance:** representative multi-table temporal/journey jobs with measured resource bounds.
- **Privacy/security:** source-canary leakage, identifier/path fuzzing, unapproved destination denial, log redaction.

### Statistical assertions

Do not assert that random outcomes equal an exact percentage unless the algorithm guarantees exact allocation. For a Bernoulli transition with configured probability `p` and `n` eligible parents, the default acceptance tolerance is:

```text
max(0.01, 3 * sqrt(p * (1 - p) / n))
```

Use deterministic seeds and sufficient `n`. For small samples, test bounds/invariants and deterministic output instead of unstable distribution claims. Distribution tests must define the metric and threshold, such as quantile error, total-variation distance, or KS distance.

## 8. Security and privacy minimums

- The feature stays disabled by default until its phase gate enables it.
- Existing lack of authentication means development use is local/isolated only. Do not broaden listening/network exposure as part of this program.
- Journey definitions contain metadata and synthetic parameters only; they must not embed source-row examples or credentials.
- Direct identifiers are generated independently or through approved irreversible mappings, never copied from profiles/samples.
- Preview obeys the same privacy policy as full generation.
- Logs and evidence use opaque IDs and aggregate metrics. No payload bodies or source values.
- Output adapters accept registered destinations, never arbitrary filesystem paths, URIs, topics, catalogs, schemas, or tables without policy validation.
- Kafka/script execution, arbitrary Jinja/Python modules, and subprocesses are out of scope.

## 9. Definition of done

A phase is done only when:

- all requirement IDs are implemented or explicitly deferred by a product decision;
- all phase pre-checks and post-checks are recorded;
- mandatory automated and manual checks pass;
- migrations and compatibility are proven;
- performance remains within the phase budget;
- documentation and OpenAPI are current;
- no new P0/P1 correctness, privacy, security, or data-loss defect remains;
- the phase evidence document is complete and reviewed.
