# Chitral backend

FastAPI application that stores the canvas semantic model (SQLite) and drives
connector introspect / import / synthetic generation.

## Requirements

- Python ≥ 3.12
- [uv](https://docs.astral.sh/uv/)

## Setup

```bash
cd backend
uv sync --extra connectors   # Snowflake, Postgres, MySQL, pandas, etc.
# or: uv sync                 # core only
```

## Run

```bash
uv run run.py
# → http://localhost:8000  (docs at /docs, health at /health)
```

On first start, `chitral.db` is created and upgraded to the current Alembic
revision. Existing pre-Alembic databases are adopted without replacing rows.

## Metadata migrations

Application startup runs `alembic upgrade head` through `init_db()`. For manual
inspection or controlled operations from this directory:

```bash
uv run alembic current
uv run alembic history
uv run alembic upgrade head
```

Create a reviewed revision with `uv run alembic revision -m "description"`.
Every schema change must include fresh-install, upgrade, idempotency, and
downgrade/re-upgrade tests; do not restore ad-hoc startup DDL.

## Configuration

Optional `backend/.env` (see also root [`developers.md`](../developers.md)):

| Variable | Default | Notes |
|----------|---------|-------|
| `DATABASE_URL` | `sqlite:///./chitral.db` | App metadata DB |
| `CORS_ORIGINS` | localhost Vite/CRA origins | JSON array of origins |
| `OPENAI_API_KEY` | unset | Optional; LLM JSON column synthesis |
| `ARTIFACT_DIR` | system temp | Disk-backed synthesis artifacts |
| `DATASOURCE_ENCRYPTION_KEY` | unset | Fernet key for saved credentials; if unset, auto-generated at `backend/.datasource_key` |
| `GENERATION_SPECS_ENABLED` | `false` | Enables immutable generation-spec APIs after Phase 1 acceptance |
| `TEMPORAL_GENERATION_ENABLED` | `false` | Enables temporal table generation after Phase 3 acceptance |
| `JOURNEY_GENERATION_ENABLED` | `false` | Enables journey/event generation after Phase 4 acceptance |
| `GENERATION_PREVIEW_ENABLED` | `false` | Enables the bounded preview/quality API after Phase 5 acceptance |
| `LAKEHOUSE_PUBLICATION_ENABLED` | `false` | Enables Lakehouse publication after Phase 6 acceptance |
| `GENERATION_EXECUTION_MAX_TABLES` | `50` | Conservative emergency table cap after compilation |
| `GENERATION_EXECUTION_MAX_ROWS` | `100000000` | Compiled/profiled logical-row cap |
| `GENERATION_EXECUTION_MAX_ESTIMATED_BYTES` | `53687091200` | Estimated and final local-output byte cap |
| `GENERATION_EXECUTION_MAX_ACTIVE_JOBS` | `8` | Pending plus running concurrency quota |
| `GENERATION_EXECUTION_DEADLINE_SECONDS` | `3600` | Persisted cooperative deadline |
| `GENERATION_DESTINATION_ALLOWLIST_ENFORCED` | `false` | Require `GENERATION_ALLOWED_SINK_IDS` for saved sinks |

Generation specification admission limits can be overridden with
`GENERATION_SPEC_MAX_PAYLOAD_BYTES`, `GENERATION_SPEC_MAX_STRING_LENGTH`,
`GENERATION_SPEC_MAX_DATASETS`, `GENERATION_SPEC_MAX_RELATIONSHIPS`,
`GENERATION_SPEC_MAX_EVENT_DEFINITIONS`,
`GENERATION_SPEC_MAX_TEMPORAL_CONSTRAINTS`,
`GENERATION_SPEC_MAX_TRANSITIONS`, `GENERATION_SPEC_MAX_OUTPUTS`,
`GENERATION_SPEC_MAX_GRAPH_NODES`, `GENERATION_SPEC_MAX_GRAPH_EDGES`,
`GENERATION_SPEC_MAX_DURATION_MS`, and
`GENERATION_SPEC_MAX_OCCURRENCES`. Temporal execution additionally uses
`TEMPORAL_ANCHOR_MEMORY_LIMIT_BYTES` and `TEMPORAL_BATCH_SIZE`. Defaults are documented in
`app/core/config.py` and match the Phase 1 product limits.
Journey compilation also enforces `JOURNEY_MAXIMUM_EXPANSION_ROWS` before
known-size work is admitted and repeats the capacity check against actual root
rows during execution. Each vectorized engine call is independently capped by
`JOURNEY_BATCH_MAXIMUM_ROWS` (default one million logical rows).
Preview limits are `PREVIEW_DEFAULT_ROWS_PER_TABLE=100`,
`PREVIEW_MAXIMUM_ROWS_PER_TABLE=500`, `PREVIEW_MAXIMUM_BYTES=10485760`,
`PREVIEW_DEADLINE_SECONDS=30`, `PREVIEW_MAXIMUM_HISTOGRAM_BINS=20`, and
`PREVIEW_MAXIMUM_DIAGNOSTICS=100`. They may be configured downward. Set a
deployment-specific `QUALITY_SIGNING_KEY` outside local development.
Reference output planning uses `OUTPUT_TARGET_PART_BYTES=268435456` and
`OUTPUT_MAXIMUM_PARTS_PER_TABLE=1024`; deployments may lower these values for
tests or constrained environments.

### Versioned generation specifications

Set `GENERATION_SPECS_ENABLED=true` only after the Phase 1 gate is accepted.
The feature adds these `/api/generation-specs` operations:

- create/list draft identities;
- read or replace a draft with revision/ETag concurrency checks;
- validate and publish a draft;
- read an exact immutable published version;
- clone a published version into a new draft.

Create and clone support an optional `Idempotency-Key` header. Published
versions cannot be updated or deleted. Specification payloads contain semantic
metadata and saved destination references only—never connector credentials,
source rows, or inline destination secrets. Enabling this flag also validates
existing `/api/synthetic/generate` requests through an ephemeral compatibility
plan; it does not persist them or change generated data.

Published temporal specifications expose a read-only compiled dependency view
with relational and temporal nodes/edges kept separate. Phase 2 validates event
table/discriminator mappings, actor paths and keys, timestamp/discriminator/
correlation types, occurrence bounds, temporal null behavior, propagated time
intervals, and cycles. These mappings live only inside versioned generation
specifications; the existing `relationships` table/API retains its relational
PK/FK/fan-out meaning. No temporal execution endpoint is enabled in Phase 2.

Phase 3 adds an internal typed executor behind
`TEMPORAL_GENERATION_ENABLED=false`. It first generates the same relationship-
valid base tables through `ProfileSynthesizer`, then enforces all compiled
timestamp intervals before atomically exposing Parquet artifacts. Direct
parent-field rules use a vectorized in-stream path; complex event/discriminator
mapping uses bounded private staging with SQLite spill. Both paths fail closed
for unavailable required anchors, impossible windows, cancellation, or hard
quality violations. There is still no public execution route until the later
job/preview/output phases add their complete API boundary.

Phase 4 adds a typed internal journey engine behind
`JOURNEY_GENERATION_ENABLED=false`. Published journey plans compile complete
independent/exclusive allocation semantics, four bounded delay distributions,
occurrence limits, actor/correlation policies, stable event identities, DAG
order, bounded self-repetition, and conservative expansion admission. The
array-oriented executor produces deterministic logical events and independent
allocation/delay/correlation evidence across batch sizes, scheduling, retries,
and discriminator/table-per-event materialization. It does not add a public
route or enable the feature; Phase 5 supplies the bounded preview and quality
gate API.

Phase 5 adds the side-effect-free published-version preview endpoint behind
`GENERATION_PREVIEW_ENABLED=false`. Preview requests cannot name an output or
destination. They return bounded synthetic samples, UTC histograms, plan/state
projections, transition summaries, safe diagnostics, and a versioned quality
attestation. Secret/authentication fields block acceptance and never appear in
samples; identifier-shaped fields are newly synthesized. The quality registry
independently covers schema, rows, uniqueness, FK, ordering, temporal,
transition, delay, correlation, and privacy. Only a server-signed accepted
attestation from the same execution can cross the internal publication guard.

Phase 6 adds a destination-neutral transactional output contract, the
downloadable Parquet reference adapter, and the selected Apache Iceberg REST/S3
adapter. The Iceberg path uses server-owned destination/namespace allowlists,
REST SigV4, the AWS workload credential chain, exact schema/partition checks,
bounded S3 files, one multi-table REST commit, snapshot-based ambiguity
recovery, and immutable per-table receipts. Existing-table append is verified
against the isolated Apache REST/MinIO fixture. Atomic creation of an absent
multi-table bundle is not supported by that fixture, so `create` is disabled by
default unless a registered catalog has separately proven the stronger
capability. Sequential per-table fallback is forbidden and
`LAKEHOUSE_PUBLICATION_ENABLED` remains false pending the Phase-6 platform and
product approvals. See `docs/architecture/iceberg-rest-s3-output.md`.

### Security (local single-user)

- **No authentication** on API routes.
- Saved data-source credentials are Fernet-encrypted in `chitral.db`
  (`config` is an envelope with `_enc` / `ciphertext` / `summary`). Decrypt
  happens only server-side when connecting. Legacy plaintext rows still work.
  Pin the key with `DATASOURCE_ENCRYPTION_KEY` (or keep `.datasource_key`
  private). List/read responses expose only `config_summary`.
  If you don't set DATASOURCE_ENCRYPTION_KEY, a key is auto-generated at backend/.datasource_key. Saved datasource credentials are not portable across machines or fresh clones unless you pin that env var (or copy the key file along with the database).

## Tests

```bash
uv run pytest -v
uv run ruff check app tests
uv run ruff format --check app tests
uv run mypy app tests
# Integration (Docker DBs from repo root):
#   make test-db-up && make test-postgres
# Iceberg REST + S3-compatible fixture (repo root):
#   make test-iceberg && make test-iceberg-down
```

## Layout

See [`ARCHITECTURE.md`](ARCHITECTURE.md) for modules (`app/api`, `app/connectors`,
`app/generation`, etc.).
