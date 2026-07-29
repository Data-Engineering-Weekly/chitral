# Backend Architecture

Agent-friendly reference for the SynthLayer backend.
Read this before making changes to understand how the pieces fit together.

---

## Quick Orientation

```
app/
├── main.py              ← FastAPI app, lifespan, router mounting
├── core/                ← config, database, job store
├── models/              ← SQLAlchemy ORM (Dataset, Field, Metric, Relationship)
├── schemas/             ← Pydantic request/response validation
├── crud/                ← database operations + audit logging
├── api/                 ← HTTP route handlers (5 routers)
├── connectors/          ← warehouse + synthesis abstractions
│   ├── base.py          ← ABCs: BaseConnector, BaseRelationshipInferrer,
│   │                       BaseSynthesizer, ProfileProvider
│   ├── snowflake/       ← Snowflake connector (client, profiler, sampler, inferrer)
│   └── sqlite/          ← SQLite connector (client, profiler, sampler)
└── generation/          ← profile-driven synthesis engine (DEFAULT)
    ├── engine.py        ← ProfileSynthesizer (BaseSynthesizer impl)
    ├── rng.py           ← deterministic seeded streams
    ├── column_generators.py / keys.py / json_generators.py
    ├── graph.py         ← topological sort + join resolution
    └── quality.py       ← generated-vs-profile scoring
```

Entry point: `run.py` → launches `uvicorn` on `0.0.0.0:8000`.

---

## Layered Architecture

```
HTTP request
    │
    ▼
┌──────────┐   Pydantic validation   ┌───────────┐   ORM operations   ┌──────────┐
│  api/    │ ──────────────────────► │  crud/    │ ─────────────────► │  models/ │
│ (routes) │   via schemas/          │           │   + audit log       │  (ORM)   │
└──────────┘                         └───────────┘                     └──────────┘
    │
    │  For connector/synthesis operations:
    ▼
┌────────────────┐
│  connectors/   │
│  (base ABCs)   │
│    ├── snowflake/
│    └── sqlite/
└────────────────┘
```

Data flows top-down. Each layer only imports from layers below it.

---

## Core (`app/core/`)

| File | Purpose |
|---|---|
| `config.py` | `pydantic_settings.BaseSettings` → `settings` singleton. Database URL, CORS origins, app version. Loads from `.env`. |
| `database.py` | SQLAlchemy engine + `SessionLocal`. `get_db()` is a FastAPI dependency (session-per-request). `init_db()` creates tables. `reset_db()` drops and recreates. |
| `jobs.py` | Thread-safe in-memory `JobStore` for async synthesis jobs. `JobStatus` enum: PENDING → RUNNING → DONE/FAILED. TTL cleanup: artifact dirs removed after 1h, metadata after 24h. |

---

## Models (`app/models/`)

All inherit from `Base` (SQLAlchemy `DeclarativeBase`).

| Model | Table | Key Columns | Notes |
|---|---|---|---|
| `Dataset` | `datasets` | `id` (UUID PK), `name`, `type` (dimension/fact/view), `position_x/y` | Has `fields` one-to-many with cascade delete-orphan |
| `Field` | `fields` | `id` (UUID PK), `dataset_id` (FK), `name`, `data_type`, `is_primary_key` | Ordered by `position` |
| `Metric` | `metrics` | `id` (UUID PK), `name`, `formula` | Standalone, no FK relationships |
| `Relationship` | `relationships` | `id`, `source_id`, `target_id`, `relationship_type`, `column_pairs` (JSON) | `column_pairs` entries have `role`: `"join_key"` or `"constraint"` |
| `AuditLog` | `audit_log` | `entity_type`, `entity_id`, `action`, `changes` (JSON) | Every CRUD mutation is logged |

---

## Schemas (`app/schemas/`)

Pydantic v2 models with `ConfigDict(populate_by_name=True)` for camelCase alias support.

| File | Key Schemas |
|---|---|
| `dataset.py` | `FieldSchema`, `DatasetCreate`, `DatasetUpdate`, `DatasetResponse`, `PaginatedDatasetsResponse`, `LineageResponse` |
| `metric.py` | `MetricCreate`, `MetricUpdate`, `MetricResponse` |
| `relationship.py` | `ColumnPairSchema`, `RelationshipCreate`, `RelationshipResponse` |
| `connector.py` | `SnowflakeCredentials`, `SQLiteCredentials` (discriminated union on `connector_type`), `IntrospectRequest/Response`, `ImportRequest/Response` |
| `synthetic.py` | `TableSynthesisConfig`, `SynthesisRequest` (polymorphic credentials via `Discriminator`), `SynthesisJobResponse`, `SynthesisStatusResponse` |

---

## CRUD (`app/crud/crud.py`)

All functions take a `Session` parameter. Patterns:

- **Audit logging**: every create/update/delete writes an `AuditLog` entry.
- **Batch support**: `create_dataset()` and `create_relationship()` accept `autocommit=False` for atomic multi-entity imports.
- **Field replacement**: `update_dataset()` deletes all existing fields and recreates them (full replacement, not partial merge).
- **Lineage traversal**: `get_dataset_lineage()` does BFS traversal of relationship graph with configurable upstream/downstream depth.

---

## API Routes (`app/api/`)

Five routers, all mounted under `/api`:

| Router | Prefix | Endpoints |
|---|---|---|
| `datasets.py` | `/datasets` | CRUD + `GET /search/{query}` + `GET /{id}/lineage` |
| `metrics.py` | `/metrics` | CRUD |
| `relationships.py` | `/relationships` | `POST`, `GET` (list), `DELETE /{id}` |
| `connectors.py` | `/connectors` | `POST /snowflake/test\|introspect\|infer-relationships\|import`, `POST /sqlite/test\|introspect\|import` |
| `synthetic.py` | `/synthetic` | `POST /generate` (→ 202), `GET /jobs/{id}`, `GET /jobs/{id}/download` |
| `datasources.py` | `/datasources` | Saved connections with a `role` — `source` (real data, profiled) or `sink` (synthetic data destination): CRUD + `POST /{id}/test\|introspect\|import` (credentials Fernet-encrypted in the app DB, decrypted server-side only — never returned by any API) |

Additional endpoints in `main.py`:
- `GET /health` — health check
- `GET /api/export/osi` — OSI-compliant YAML export
- `GET /spec` + `POST /spec` — legacy React Flow frontend compatibility

---

## Connector Abstractions (`app/connectors/base.py`)

Three independent ABCs — designed for mix-and-match:

```python
class BaseConnector(ABC):           # Schema introspection
    def test_connection() -> bool
    def list_databases() -> list[str]
    def list_schemas(database) -> list[str]
    def list_tables(database, schema) -> list[TableInfo]
    def describe_table(database, schema, table) -> list[FieldInfo]

class BaseRelationshipInferrer(ABC): # Query log JOIN mining
    def fetch_query_logs(...) -> list[str]
    def infer_relationships(...) -> list[InferredRelationship]

class BaseSynthesizer(ABC):          # Synthetic data generation
    def __init__(datasets, relationships, profiles)
    def train(samples: list[TableSample]) -> None
    def generate(scale: float) -> SynthesisResult

class ProfileProvider(ABC):          # Pluggable source of profiling statistics
    def get_table_profiles(database, schema, table_names, column_types_map)
    def get_relationship_profiles(database, schema, rel_specs)
```

**ProfileProvider** is the seam for external profiling systems: the
generation engine consumes profiles only through this interface. The
default `ConnectorProfileProvider` runs SynthLayer's aggregate SQL
profilers (`BaseProfiler`); an organization with an existing profiling /
metadata store can implement the ABC and return `TableProfile` /
`RelationshipProfile` objects built from statistics it already has — no
warehouse queries needed. `derive_generation_hints()` (in
`snowflake/profiler.py`) fills pk_strategy/uniqueness on hand-built
profiles.

Shared data types also in `base.py`: `TableInfo`, `FieldInfo` (incl.
`is_unique` for declared single-column UNIQUE), `InferredRelationship`,
`SynthesisResult`, `ConnectorError`.

`ConnectorError` has two tiers: `user_message` (safe for API response) and `technical_detail` (for server logs only).

---

## Snowflake Connector (`app/connectors/snowflake/`)

| File | Class | Purpose |
|---|---|---|
| `client.py` | `SnowflakeConnector` | `BaseConnector` impl. INFORMATION_SCHEMA queries for introspection. PK detection via CONSTRAINT_COLUMN_USAGE. |
| `inferrer.py` | `SnowflakeRelationshipInferrer` | `BaseRelationshipInferrer` impl. Mines QUERY_HISTORY for JOIN patterns using `sqlglot`. Handles: ON, USING, compound AND, CTEs, subqueries, aliases. |
| `transformer.py` | `SnowflakeTransformer` | Stateless mapper: Snowflake types → SynthLayer canonical types. Infers dataset type from naming (`fct_` → fact, `dim_` → dimension). Positions datasets in a grid. |
| `profiler.py` | `SnowflakeProfiler` | Aggregate SQL (COUNT, MIN, MAX, AVG, STDDEV, COUNT DISTINCT) against full tables. JSON schema discovery for VARIANT columns. **No row data leaves Snowflake.** |
| `sampler.py` | `SnowflakeSampler` | `TABLESAMPLE SYSTEM` with `ORDER BY RANDOM()` fallback. Flattens JSON columns post-sample. Returns `TableSample` (in-memory DataFrame). |
| `json_flattener.py` | (functions) | `discover_json_schema()` → profile JSON keys. `flatten_json_column()` → expand to virtual scalar columns. `reconstruct_json_column()` → reassemble after synthesis. |

---

## SQLite Connector (`app/connectors/sqlite/`)

Mirrors Snowflake connector with SQLite-compatible SQL. Returns the **same dataclasses** (`TableProfile`, `ColumnProfile`, `TableSample`) so the synthesizer works unchanged.

| File | Class | Notes |
|---|---|---|
| `client.py` | `SQLiteConnector` | `PRAGMA table_info` for columns. Auto-detects JSON columns (samples 20 TEXT values, checks if 80%+ parse as JSON). Optional `_synthlayer_column_types` metadata table for original Snowflake types. |
| `profiler.py` | `SQLiteProfiler` | No `STDDEV` in SQLite → manual variance via `AVG(x*x) - AVG(x)^2`. JSON schema discovery via `json_tree()`. |
| `sampler.py` | `SQLiteSampler` | `ORDER BY RANDOM() LIMIT ?` via `pd.read_sql_query()`. |

---

## Synthesis Pipeline

One engine: profile-driven generation. No sampling, no model training —
values are sampled directly from enriched profile statistics. Linear
scaling (millions of rows), bounded memory, deterministic via `seed`.

Jobs authenticate with exactly one of `datasource_id` (a saved data
source — credentials and database/schema resolved server-side) or inline
`credentials`. An optional `sink_id` (a saved connection with the `sink`
role) materializes the generated tables into that database after
generation (`app/generation/sink.py`, progress step `writing`):
same-named tables are replaced; a sink failure surfaces as a job warning
while the download remains available. SQLite sinks are fully tested;
Snowflake sinks use batched INSERTs (staged COPY is future work). Each job is capped at **3 tables** (deliberate, small
selections; the UI enforces the same cap). Larger schemas run as
multiple jobs — e.g. for the marketing playground: job 1
`customers+campaigns+conversions` (fan-out + cross-table conditioning),
job 2 `channels+campaigns+campaign_daily_spend` (ordering + composite
key), job 3 `ads+ad_events` (discriminator). Excluding a referenced
parent degrades gracefully: the engine warns and falls back to value
generation for that FK.
The `SynthesisRequest.engine` field (`Literal["profile"]`) is the seam
for future engines; the history and capability comparison behind the
single-engine decision is recorded in
[`spec/sdv-deprecation.md`](../spec/sdv-deprecation.md).

Flow orchestrated by `_run_synthesis_pipeline()` in `api/synthetic.py`:

```
POST /api/synthetic/generate          {engine: "profile", seed?}
    │
    │  HTTP 202 (immediate)
    │
    ▼  ThreadPoolExecutor (max_workers=4)
    │
    ├─ 1. Profile ──► ProfileProvider.get_table_profiles()
    │                  (aggregate stats only: null/distinct counts,
    │                   quantile sketches, string patterns, true rates,
    │                   JSON schemas w/ type_mix, uniqueness hints)
    │
    ├─ 2. Filter  ──► relationships between selected tables only
    │
    ├─ 3. Fan-out  ──► ProfileProvider.get_relationship_profiles()
    │                   (children-per-parent quantiles + exact histogram
    │                   when referenced parents ≤500, childless ratio)
    │                   + get_conditioned_child_profiles() for
    │                   relationships with a conditioning_column
    │
    ├─ 4. Generate ──► ProfileSynthesizer.generate_to_sink()
    │                   topological order; per column:
    │                   rng = sha256(seed, table, column, batch)
    │                   PK/unique → collision-free by construction
    │                   FK → fan-out-weighted parent key sampling
    │                   JSON → structural tier (or LLM template pool
    │                          for opted-in llm_json_columns)
    │                   100k-row pyarrow batches → Parquet on disk
    │
    └─ 5. Score    ──► quality.evaluate(): generated vs profiled
                        quantiles/TV-distance/null-rate/uniqueness
```

Progress updates written to `JobStore` at each stage. Poll via
`GET /api/synthetic/jobs/{id}` (returns `engine` + effective `seed`).
Download via `GET /api/synthetic/jobs/{id}/download?format=csv|parquet` —
the ZIP is built batch-wise from disk-backed Parquet artifacts
(`core/artifacts.py`) and supports repeat downloads until the 1h TTL.

### ProfileSynthesizer internals (`app/generation/`)

- **Determinism**: every draw comes from `derive_rng(seed, *namespace)`
  (SHA-256). Same seed → byte-identical output; batches are independent
  streams, so generation order can't change results.
- **Uniqueness by construction**: sequential PKs offset by global row
  index; uuid PKs from 128 random bits; pattern PKs/unique strings get a
  global-index suffix; unique floats/datetimes use a stratified
  inverse-CDF grid. Never a seen-set (would break streaming batches).
- **FK fan-out**: per-parent weights drawn once from the profiled fan-out
  distribution — the exact sorted histogram (`fanout_counts`) when
  referenced parent count ≤ `FANOUT_EXACT_THRESHOLD` (500), otherwise
  the 21-point quantile sketch (`fanout_quantiles`). For the exact
  histogram, weights use rank-based empirical quantiles (each parent's
  uniform rank maps to the corresponding point in the sorted count
  array). A profiled fraction of parents is zeroed (childless), then
  `searchsorted` sampling — preserves skew while guaranteeing integrity.
  Future Postgres (and other) profilers should populate `fanout_counts`
  in `_profile_one_relationship` under the same threshold so generation
  needs no connector-specific logic.
- **JSON tiers**: fidelity stops at the TOP LEVEL — only depth-1 key
  paths are generated to match the profile (presence rates, type
  polymorphism via `type_mix` e.g. `{"string": .6, "number": .4}`, value
  distributions). Nested paths keep their discovered key structure and
  value type but carry random values; correspondingly, profilers skip
  top-value and per-path stat queries for nested paths (cheaper scans).
  `TemplateJsonGenerator` (opt-in via
  `TableSynthesisConfig.llm_json_columns`) calls the LLM once for ~100
  templates, then samples + mutates profiled top-level slots at scale
  (nested template values kept verbatim) — LLM cost is O(1) per column.
- **Constraint pairs**: `role="constraint"` columns are copied from the
  exact parent row each FK sampled (`ForeignKeyGenerator.last_indices`),
  guaranteeing cross-table co-match during generation, not post-hoc.
- **Memory**: one 100k-row batch + retained parent join-column arrays —
  independent of total row count. ~1M rows × 20 columns in seconds.
- **Fidelity features** (all configured through the UI, persisted on the
  model — `Dataset.synthesis_config` JSON column and
  `Relationship.correlated_fanout`; additive SQLite migration via
  `_ensure_additive_columns` in `core/database.py`):
  - *Ordering rules* (`generation/constraints.py`): declared
    `lower <= higher` column pairs enforced exactly per batch by swapping
    out-of-order pairs (preserves the pair's union multiset);
    independently re-verified by `quality.PairOrderCollector` (violation
    ⇒ hard 0).
  - *Composite unique keys* (`generation/composite.py`): per-member value
    pools + an affine bijection `(a·g+b) mod prod(m_j)` over the global
    row index → mixed-radix digits index the pools. Tuples are provably
    distinct, statelessly, across batches. Member marginals flatten
    toward their pools (numeric pools are quantile-spaced, so shape is
    roughly kept); FK members sample deduped parent keys (integrity kept,
    fan-out shape replaced). `quality.TupleUniqueCollector` hard-checks.
  - *Correlated fan-out*: opted-in relationships (per-edge toggle) share
    one per-parent uniform "hotness" vector (`derive_rng(seed, "fanout",
    parent)`), each mapped through its own fan-out distribution (exact
    histogram or quantile sketch) — hot parents are hot in every opted-in
    child table, rank-correlated, zero profiling cost. Flag off ⇒
    byte-identical to pre-feature output.
  - *Conditional profiling* (discriminator column, ≤20 groups, rarer →
    "__other__"): profilers collect per-group `GroupStats` (quantiles,
    category freqs, null/true rates) for one configured column per table;
    the engine draws one group id per row and every conditioned column
    samples from its group's distribution — row-coherent cross-column
    correlation. Largest 3 groups get per-group quality spot checks.
  - *Cross-table conditioning* (HMA-style, per-relationship
    `conditioning_column` naming a PARENT attribute): child columns are
    profiled per parent-group over the child↔parent JOIN
    (`profile_conditioned_children` → `ConditionedChildProfile`), and at
    generation each child row INHERITS the group of the parent row its
    FK sampled (`ForeignKeyGenerator.last_indices` →
    `_ParentConditioningContext.derive_group_ids`; no rng draw) — e.g.
    "customer"-stage parents get purchase-heavy, high-revenue
    conversions. NULL-fk rows fall back to the base distribution; a
    table's OWN discriminator takes precedence (conditioning skipped
    with a warning). Parent columns read by row index (constraint
    co-match, conditioning) are retained full-length with null masks and
    FK indices are translated through `_retained_keep_idx`, keeping
    parent-row alignment even when the join column has nulls.
- **Known limitations**: correlations between columns NOT covered by a
  discriminator/ordering/conditioning rule remain independent;
  cross-table conditioning keys on ONE declared parent attribute (HMA
  conditions on the parent's entire row jointly); composite keys across
  tables and multi-discriminator conditioning are not modeled.

### Adding a synthesis engine

`BaseSynthesizer` defines the interface; `ProfileSynthesizer` is the sole
implementation. To add another (e.g. REaLTabFormer):

1. Create a module implementing `BaseSynthesizer`
2. Widen `SynthesisRequest.engine` and branch in
   `_run_synthesis_pipeline()` in `app/api/synthetic.py`
3. The profiling and API layers remain unchanged

Shared graph utilities (`topological_sort`, `resolve_join_columns`) live
in `app/generation/graph.py` so every engine orders tables and resolves
join columns identically.

---

## Test Structure

```
tests/
├── test_inferrer.py              # sqlglot JOIN extraction + relationship inference
├── synthetic/
│   ├── test_profiler.py          # SnowflakeProfiler (incl. quantile/pattern batches)
│   ├── test_profile_enrichment.py# enrichment vs real SQLite (no mocks)
│   ├── test_sampler.py           # SnowflakeSampler (few-shot JSON extraction)
│   ├── test_sqlite_profiler.py   # SQLiteProfiler
│   ├── test_sqlite_sampler.py    # SQLiteSampler
│   ├── test_json_flattener.py    # JSON schema discovery
│   ├── test_synthetic_api.py     # /api/synthetic/* endpoints
│   └── test_jobs.py              # JobStore thread safety + TTL
└── generation/                   # profile engine — REAL code, no mocks
    ├── conftest.py               # profile fixtures + ORM stand-ins
    ├── test_rng.py               # determinism, stream independence
    ├── test_column_generators.py # statistical assertions on 100k samples
    ├── test_keys.py              # PK uniqueness, FK integrity + fan-out shape
    ├── test_json_generators.py   # structural tier + LLM template tier (stubbed LLM)
    ├── test_engine.py            # e2e ProfileSynthesizer: determinism, constraints
    ├── test_constraints.py       # ordering rules
    ├── test_composite.py         # composite unique keys
    ├── test_cross_table.py       # F5 parent-attribute conditioning
    ├── test_artifacts.py         # Parquet streaming, download ZIPs, 1M-row smoke
    └── test_tpch_golden.py       # @slow: real TPC-H (duckdb dbgen) golden e2e
```

No mocking of heavy libraries is needed anywhere — the engine is pure
numpy/pyarrow, so tests exercise real code with statistical tolerances.

**Running tests**: always use `uv run pytest` from the `backend/` directory with the virtualenv activated. See `AGENTS.md` for exact commands.

---

## Key Design Decisions

1. **Privacy-first**: real data exists only in-memory during synthesis. Credentials are never persisted. `ConnectorError` separates user-safe messages from technical details.

2. **Atomic imports**: connector import endpoints create all datasets + relationships in a single transaction, rolled back on any failure. Duplicate dataset names are skipped with warnings.

3. **Audit trail**: every CRUD mutation writes to `AuditLog` with entity type, action, and change diff.

4. **Connector independence**: `BaseConnector`, `BaseRelationshipInferrer`, and `BaseSynthesizer` are independent ABCs. Adding a new warehouse (BigQuery, Postgres) means implementing just the ABCs — no changes to the API or synthesis layers.

5. **Background jobs**: synthesis runs in a `ThreadPoolExecutor(4)`. ORM objects are eagerly loaded and detached via `make_transient()` before handoff to the background thread (which has no access to the request's database session).

6. **Optional heavy dependencies**: snowflake-connector, pandas, numpy, pyarrow, and sqlglot are behind the `connectors` extra (`uv sync --extra connectors`). The core API runs without them.

---

## Dependencies

| Group | Packages |
|---|---|
| Core | `fastapi`, `uvicorn`, `sqlalchemy`, `pydantic`, `pydantic-settings`, `aiofiles`, `pyyaml` |
| Connectors (optional) | `snowflake-connector-python`, `sqlglot==29.0.1`, `pandas`, `openai`, `numpy>=1.26`, `pyarrow>=15` |
| Dev | `pytest`, `pytest-asyncio`, `httpx`, `duckdb` (TPC-H golden fixture) |

Python version: `>= 3.12`. Package manager: `uv`.
