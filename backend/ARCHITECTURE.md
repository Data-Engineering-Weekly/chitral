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
└── connectors/          ← warehouse + synthesis abstractions
    ├── base.py          ← ABCs: BaseConnector, BaseRelationshipInferrer, BaseSynthesizer
    ├── snowflake/       ← Snowflake connector (client, profiler, sampler, synthesizer, inferrer)
    └── sqlite/          ← SQLite connector (client, profiler, sampler)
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
| `jobs.py` | Thread-safe in-memory `JobStore` for async synthesis jobs. `JobStatus` enum: PENDING → RUNNING → DONE/FAILED. TTL cleanup: ZIP bytes freed after 1h, metadata after 24h. |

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
```

Shared data types also in `base.py`: `TableInfo`, `FieldInfo`, `InferredRelationship`, `SynthesisResult`, `ConnectorError`.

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
| `synthesizer.py` | `SDVSynthesizer` | `BaseSynthesizer` impl using SDV HMASynthesizer. See [Synthesis Pipeline](#synthesis-pipeline) below. |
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

End-to-end flow orchestrated by `_run_synthesis_pipeline()` in `api/synthetic.py`:

```
POST /api/synthetic/generate
    │
    │  HTTP 202 (immediate)
    │
    ▼  ThreadPoolExecutor (max_workers=4)
    │
    ├─ 1. Profile ──► Profiler.profile_tables()
    │                  (aggregate stats, no row data transferred)
    │
    ├─ 2. Sample  ──► Sampler.sample_tables()
    │                  (TABLESAMPLE / ORDER BY RANDOM)
    │
    ├─ 3. Filter  ──► relationships between selected tables only
    │
    ├─ 4. Train   ──► SDVSynthesizer.train(samples)
    │                  ├─ drop_unknown_references (SDV utility + manual fallback)
    │                  ├─ cap high-cardinality categoricals → text
    │                  ├─ HMASynthesizer.fit(data)
    │                  └─ del samples; gc.collect()
    │
    ├─ 5. Generate ─► SDVSynthesizer.generate(scale)
    │                  ├─ HMASynthesizer.sample()
    │                  ├─ enforce constraint pairs (cross-table co-match)
    │                  ├─ reconstruct JSON columns from virtual columns
    │                  └─ evaluate_quality() → 0–100 score
    │
    └─ 6. Serialize ─► ZIP of CSVs → job_store.result
```

Progress updates written to `JobStore` at each stage. Poll via `GET /api/synthetic/jobs/{id}`. Download via `GET /api/synthetic/jobs/{id}/download` (streams ZIP, frees memory).

### SDVSynthesizer internals

The synthesizer is the only component that depends on SDV. Key implementation details:

- **Metadata building**: datasets are topologically sorted (Kahn's algorithm) so parent tables are registered before children. SynthLayer types are mapped to SDV sdtypes (`id`, `numerical`, `categorical`, `text`, `boolean`, `datetime`).
- **FK alignment**: FK columns are updated to `sdtype='id'` to match parent PK. Constraints (e.g. `ScalarRange`) are skipped for FK columns since they'll be changed to `id` sdtype.
- **Cardinality safety**: columns with >500 distinct values are classified as `text` instead of `categorical` to prevent RDT FrequencyEncoder overflow. A runtime check before `fit()` validates actual sample cardinality.
- **JSON handling**: VARIANT columns with discovered schemas are expanded into virtual scalar columns for training, then reconstructed after synthesis.
- **Constraint enforcement**: `column_pairs` with `role="constraint"` are enforced post-synthesis by overwriting child column values with the matching parent values via FK lookup.
- **Privacy**: sample DataFrames are `del`'d immediately after `fit()`, followed by `gc.collect()`. Real data never persists beyond the training step.

### Swapping the synthesis engine

`BaseSynthesizer` defines the interface. To add an alternative (e.g. REaLTabFormer):

1. Create `app/connectors/<engine>/synthesizer.py` implementing `BaseSynthesizer`
2. Change the import in `app/api/synthetic.py` from `SDVSynthesizer` to the new class
3. The profiling, sampling, and API layers remain unchanged

The backward-compatibility alias `SnowflakeSynthesizer = SDVSynthesizer` exists in `synthesizer.py` for existing references.

---

## Test Structure

```
tests/
├── test_inferrer.py              # sqlglot JOIN extraction + relationship inference
└── synthetic/
    ├── conftest.py               # Stubs entire sdv package tree with MagicMock
    ├── test_synthesizer.py       # SDVSynthesizer: metadata, train, generate, constraints
    ├── test_profiler.py          # SnowflakeProfiler
    ├── test_sampler.py           # SnowflakeSampler
    ├── test_sqlite_profiler.py   # SQLiteProfiler
    ├── test_sqlite_sampler.py    # SQLiteSampler
    ├── test_json_flattener.py    # JSON flatten/reconstruct round-trips
    ├── test_synthetic_api.py     # /api/synthetic/* endpoints
    └── test_jobs.py              # JobStore thread safety + TTL
```

**SDV stubbing** (`conftest.py`): The real SDV package takes 20-60s to import. Tests stub the entire `sdv` module tree with `MagicMock` so imports resolve instantly. This means tests verify OUR code logic, not SDV internals.

**Running tests**: always use `uv run pytest` from the `backend/` directory with the virtualenv activated. See `AGENTS.md` for exact commands.

---

## Key Design Decisions

1. **Privacy-first**: real data exists only in-memory during synthesis. Credentials are never persisted. `ConnectorError` separates user-safe messages from technical details.

2. **Atomic imports**: connector import endpoints create all datasets + relationships in a single transaction, rolled back on any failure. Duplicate dataset names are skipped with warnings.

3. **Audit trail**: every CRUD mutation writes to `AuditLog` with entity type, action, and change diff.

4. **Connector independence**: `BaseConnector`, `BaseRelationshipInferrer`, and `BaseSynthesizer` are independent ABCs. Adding a new warehouse (BigQuery, Postgres) means implementing just the ABCs — no changes to the API or synthesis layers.

5. **Background jobs**: synthesis runs in a `ThreadPoolExecutor(4)`. ORM objects are eagerly loaded and detached via `make_transient()` before handoff to the background thread (which has no access to the request's database session).

6. **Optional heavy dependencies**: SDV, snowflake-connector, pandas, and sqlglot are behind the `connectors` extra (`uv sync --extra connectors`). The core API runs without them.

---

## Dependencies

| Group | Packages |
|---|---|
| Core | `fastapi`, `uvicorn`, `sqlalchemy`, `pydantic`, `pydantic-settings`, `aiofiles`, `pyyaml` |
| Connectors (optional) | `snowflake-connector-python`, `sqlglot==29.0.1`, `sdv>=1.12`, `pandas` |
| Dev | `pytest`, `pytest-asyncio`, `httpx` |

Python version: `>= 3.12`. Package manager: `uv`.
