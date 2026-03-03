# SynthLayer – Snowflake Connector Spec

**Phase:** 2  
**Feature:** Snowflake Database Connector  
**Status:** Ready for implementation

---

## Overview

Allow users to connect SynthLayer to a Snowflake account and import real tables (as Datasets) directly onto the canvas. Relationships between datasets are **inferred by analysing historical query logs** (JOIN patterns in `QUERY_HISTORY`), not from foreign-key constraints — because Snowflake does not enforce FK constraints at query time.

The relationship inference pipeline is designed as a **pluggable abstraction** (`BaseRelationshipInferrer`) so the same approach can be applied to BigQuery, Databricks, and other warehouses in future phases.

Users then layer semantic enrichment (descriptions, AI synonyms, owner) on top of the imported schema.

This is a **read-only integration**. SynthLayer never writes back to Snowflake.

### User Story

> As a data engineer, I want to connect my Snowflake account to SynthLayer so that I can see my actual tables and relationships on the canvas — without manually typing every column.

### Success Criteria

- [ ] User can enter Snowflake credentials and get a "Connected ✓" confirmation
- [ ] User can browse databases → schemas → tables in a tree view
- [ ] User can select one or more tables and import them as Dataset nodes
- [ ] Imported datasets include all columns with correct types mapped to SynthLayer types
- [ ] Relationships between imported datasets are inferred from query log JOIN patterns
- [ ] Relationship inference confidence score is stored alongside each inferred edge
- [ ] No credentials are persisted to disk or the database

---

## Folder & File Changes

### Backend

```
backend/
└── app/
    ├── connectors/                             [NEW PACKAGE]
    │   ├── __init__.py
    │   ├── base.py                             [NEW] BaseConnector + BaseRelationshipInferrer abstractions
    │   └── snowflake/                          [NEW SUB-PACKAGE]
    │       ├── __init__.py
    │       ├── client.py                       [NEW] SnowflakeConnector (schema introspection)
    │       ├── inferrer.py                     [NEW] SnowflakeRelationshipInferrer (query log analysis)
    │       └── transformer.py                  [NEW] Raw schema + inferred edges → SynthLayer models
    ├── api/
    │   ├── __init__.py                         [EXISTING]
    │   ├── datasets.py                         [EXISTING]
    │   ├── metrics.py                          [EXISTING]
    │   ├── relationships.py                    [EXISTING]
    │   └── connectors.py                       [NEW] /api/connectors REST endpoints
    ├── models/                                 [REFACTOR — Option B]
    │   ├── __init__.py                         [MODIFY] Re-export all models
    │   ├── dataset.py                          [RENAME from models.py] Dataset, Field
    │   ├── metric.py                           [NEW FILE] Metric
    │   └── relationship.py                     [NEW FILE] Relationship, InferredRelationship
    ├── schemas/                                [REFACTOR — Option B]
    │   ├── __init__.py                         [MODIFY] Re-export all schemas
    │   ├── dataset.py                          [RENAME from schemas.py] DatasetCreate/Update/Response
    │   ├── metric.py                           [NEW FILE] MetricCreate/Update/Response
    │   ├── relationship.py                     [NEW FILE] RelationshipCreate/Response
    │   └── connector.py                        [NEW FILE] All connector request/response schemas
    ├── crud/
    │   ├── __init__.py                         [EXISTING]
    │   └── crud.py                             [EXISTING, no changes needed]
    ├── core/                                   [EXISTING, no changes needed]
    └── main.py                                 [MODIFY] Register connectors router
```

> **Package convention (Option B):** Each package uses domain-named module files (`dataset.py`, `metric.py`, `relationship.py`) rather than repeating the package name. The `__init__.py` re-exports everything so consumers always import from the package, never from the sub-module directly.
>
> ```python
> # models/__init__.py
> from .dataset import Dataset, Field
> from .metric import Metric
> from .relationship import Relationship, InferredRelationship
>
> # Any file in the codebase:
> from app.models import Dataset          # ✅ clean
> from app.schemas import DatasetCreate   # ✅ clean
> from app.schemas import ConnectorImportRequest  # ✅ clean
> ```

### Frontend

```
frontend/src/
├── components/
│   └── connectors/                        [NEW DIRECTORY]
│       ├── ConnectorsSidebar.tsx          [NEW] Slide-in panel ("Connect a source")
│       ├── SnowflakeForm.tsx              [NEW] Credential input form
│       ├── SchemaPreview.tsx              [NEW] Tree: database → schema → tables
│       └── ImportConfirmDialog.tsx        [NEW] Table selection + import button
├── hooks/
│   └── useSnowflakeIntrospect.ts          [NEW] API calls + loading/error state
└── App.tsx                                [MODIFY] Add "Connect" button to toolbar
```

---

## Backend Implementation

### 1. `app/connectors/base.py` — Abstract Interfaces

Define two independent abstractions:
- `BaseConnector` — schema introspection (same interface for all warehouses)
- `BaseRelationshipInferrer` — relationship discovery from query logs (same interface for all warehouses)

Keeping them separate means a connector and an inferrer can be mixed and matched. For example, a future Postgres connector may use `pg_stat_statements` while Snowflake uses `QUERY_HISTORY` — same calling code, different implementations.

```python
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Shared data types
# ---------------------------------------------------------------------------

@dataclass
class TableInfo:
    name: str
    schema: str
    database: str
    row_count: int | None = None
    comment: str | None = None

@dataclass
class FieldInfo:
    name: str
    data_type: str      # raw warehouse type, e.g. "NUMBER(38,0)"
    is_nullable: bool
    is_primary_key: bool
    comment: str | None = None
    # NOTE: no foreign_key field — FK constraints are not used for relationship inference

@dataclass
class InferredRelationship:
    source_table: str
    source_column: str
    target_table: str
    target_column: str
    confidence: float           # 0.0–1.0 based on JOIN frequency
    sample_query_count: int     # number of distinct queries that produced this JOIN

# ---------------------------------------------------------------------------
# BaseConnector — schema introspection
# ---------------------------------------------------------------------------

class BaseConnector(ABC):
    """Read-only schema introspection. Never executes user queries."""

    @abstractmethod
    def test_connection(self) -> bool: ...

    @abstractmethod
    def list_databases(self) -> list[str]: ...

    @abstractmethod
    def list_schemas(self, database: str) -> list[str]: ...

    @abstractmethod
    def list_tables(self, database: str, schema: str) -> list[TableInfo]: ...

    @abstractmethod
    def describe_table(self, database: str, schema: str, table: str) -> list[FieldInfo]: ...

# ---------------------------------------------------------------------------
# BaseRelationshipInferrer — query log analysis
# ---------------------------------------------------------------------------

class BaseRelationshipInferrer(ABC):
    """
    Infers relationships between tables by analysing historical query logs.
    Each warehouse implementation reads its own query history source.
    """

    @abstractmethod
    def fetch_query_logs(
        self,
        database: str,
        schema: str,
        lookback_days: int = 30,
        max_queries: int = 10_000,
    ) -> list[str]:
        """
        Return a list of raw SQL query strings from the warehouse's query history.
        Implementations must filter to SELECT statements only.
        """
        ...

    @abstractmethod
    def infer_relationships(
        self,
        database: str,
        schema: str,
        table_names: list[str],
        lookback_days: int = 30,
        min_confidence: float = 0.1,
    ) -> list[InferredRelationship]:
        """
        Parse fetched query logs, extract JOIN patterns, compute confidence scores,
        and return inferred relationships above min_confidence threshold.
        """
        ...
```

**Confidence scoring formula:**
```
confidence = queries_with_this_join / total_queries_sampled
```
A JOIN seen in 300 out of 1,000 sampled queries scores 0.30. Only joins between tables that are **both** in the imported table list are returned.

---

### 2. `app/connectors/snowflake/client.py` — SnowflakeConnector

**Dependency:** `snowflake-connector-python>=3.0`  
Add to `pyproject.toml` as an optional dependency group:

```toml
[project.optional-dependencies]
connectors = ["snowflake-connector-python>=3.0"]
```

**Implementation requirements:**
- Accept credentials as a `SnowflakeConfig` dataclass (never persisted to disk or DB)
- Use `snowflake.connector.connect()` — always close in a `finally` block
- Introspect via `INFORMATION_SCHEMA` views only (not `SHOW` commands — less portable)
- Use `INFORMATION_SCHEMA.TABLES` for row counts
- Use `INFORMATION_SCHEMA.COLUMNS` for column metadata + PK detection via `INFORMATION_SCHEMA.TABLE_CONSTRAINTS`
- Raise `ConnectorError(user_message, technical_detail)` on all failures — never expose raw exceptions to the API layer

```python
from dataclasses import dataclass
from app.connectors.base import BaseConnector

@dataclass
class SnowflakeConfig:
    account: str        # e.g. "myorg-myaccount"
    user: str
    password: str
    warehouse: str
    role: str | None = None
    database: str | None = None

class SnowflakeConnector(BaseConnector):
    def __init__(self, config: SnowflakeConfig): ...
```

**`list_tables` SQL:**
```sql
SELECT TABLE_NAME, TABLE_SCHEMA, TABLE_CATALOG, ROW_COUNT, COMMENT
FROM INFORMATION_SCHEMA.TABLES
WHERE TABLE_SCHEMA = :schema
  AND TABLE_TYPE = 'BASE TABLE'
ORDER BY TABLE_NAME
```

**`describe_table` SQL** (joins COLUMNS + TABLE_CONSTRAINTS to resolve PK flag):
```sql
SELECT
    c.COLUMN_NAME,
    c.DATA_TYPE,
    c.IS_NULLABLE,
    c.CHARACTER_MAXIMUM_LENGTH,
    c.NUMERIC_PRECISION,
    c.NUMERIC_SCALE,
    c.COMMENT,
    CASE WHEN tc.CONSTRAINT_TYPE = 'PRIMARY KEY' THEN TRUE ELSE FALSE END AS IS_PRIMARY_KEY
FROM INFORMATION_SCHEMA.COLUMNS c
LEFT JOIN INFORMATION_SCHEMA.CONSTRAINT_COLUMN_USAGE ccu
    ON c.TABLE_NAME = ccu.TABLE_NAME AND c.COLUMN_NAME = ccu.COLUMN_NAME
LEFT JOIN INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc
    ON ccu.CONSTRAINT_NAME = tc.CONSTRAINT_NAME AND tc.CONSTRAINT_TYPE = 'PRIMARY KEY'
WHERE c.TABLE_CATALOG = :database
  AND c.TABLE_SCHEMA = :schema
  AND c.TABLE_NAME = :table
ORDER BY c.ORDINAL_POSITION
```

> **Note:** Snowflake allows FK constraint definitions but does **not enforce them** — they are metadata only. Therefore `SnowflakeConnector` does **not** implement `get_foreign_keys()`. Relationship discovery is handled entirely by `SnowflakeRelationshipInferrer`.

---

### 3. `app/connectors/snowflake/inferrer.py` — SnowflakeRelationshipInferrer

Implements `BaseRelationshipInferrer` using Snowflake's `QUERY_HISTORY` to extract JOIN patterns at scale.

```python
from app.connectors.base import BaseRelationshipInferrer, InferredRelationship

class SnowflakeRelationshipInferrer(BaseRelationshipInferrer):
    def __init__(self, config: SnowflakeConfig): ...
```

**`fetch_query_logs` SQL** — reads from `SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY` (requires `SNOWFLAKE` database access, available to `ACCOUNTADMIN` or `SYSADMIN`):

```sql
SELECT QUERY_TEXT
FROM SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY
WHERE EXECUTION_STATUS = 'SUCCESS'
  AND QUERY_TYPE = 'SELECT'
  AND DATABASE_NAME = :database
  AND SCHEMA_NAME = :schema
  AND START_TIME >= DATEADD('day', -:lookback_days, CURRENT_TIMESTAMP())
ORDER BY START_TIME DESC
LIMIT :max_queries
```

> **Scalability note:** `ACCOUNT_USAGE.QUERY_HISTORY` has ~99 days of history and returns results with up to 3 hours latency. For near-real-time data, fall back to `INFORMATION_SCHEMA.QUERY_HISTORY` (last 7 days, live). The inferrer should try `ACCOUNT_USAGE` first and fall back gracefully.

**`infer_relationships` algorithm:**

```
1. Call fetch_query_logs() → list of SQL strings
2. For each SQL string:
   a. Parse with sqlglot (pip: sqlglot) — a pure-Python SQL parser with Snowflake dialect
   b. Extract all explicit JOINs: (left_table.column = right_table.column)
   c. Normalise table names to uppercase, strip schema prefix if present
   d. Skip JOINs where either table is not in the imported table_names list
   e. Accumulate join_counts: dict[(source, src_col, target, tgt_col)] → int
3. total_queries = len(query_logs)
4. For each accumulated join:
   confidence = join_counts[join] / total_queries
   if confidence >= min_confidence:
       yield InferredRelationship(..., confidence=confidence, sample_query_count=join_count)
5. Deduplicate: if (A→B) and (B→A) both appear, keep the one with higher confidence
   and set direction based on which side appears more often as the JOIN driver
```

**Parser dependency:**
```toml
connectors = [
    "snowflake-connector-python>=3.0",
    "sqlglot==29.0.1",     # SQL parser — pinned to latest stable; Snowflake dialect built-in
]
```

**Why `sqlglot`:** It supports Snowflake, BigQuery, Spark, DuckDB dialects out of the box. When we add future connectors, `SnowflakeRelationshipInferrer` becomes the template and only the `fetch_query_logs()` SQL changes per warehouse.

**Usage pattern with sqlglot 29.0.1:**
```python
import sqlglot
import sqlglot.expressions as exp

def extract_joins(sql: str) -> list[tuple[str, str, str, str]]:
    """Returns list of (left_table, left_col, right_table, right_col) from JOIN ON conditions."""
    try:
        parsed = sqlglot.parse_one(sql, dialect="snowflake")
    except sqlglot.errors.ParseError:
        return []   # malformed SQL — skip silently

    joins = []
    for join in parsed.find_all(exp.Join):
        condition = join.args.get("on")
        if isinstance(condition, exp.EQ):
            left, right = condition.left, condition.right
            if isinstance(left, exp.Column) and isinstance(right, exp.Column):
                joins.append((
                    left.table.upper() if left.table else None,
                    left.name.upper(),
                    right.table.upper() if right.table else None,
                    right.name.upper(),
                ))
    return [(l, lc, r, rc) for l, lc, r, rc in joins if l and r]
```

---

### 4. `app/connectors/snowflake/transformer.py` — Type Mapping + Model Builder

Converts raw `TableInfo`/`FieldInfo` objects and `InferredRelationship` objects into SynthLayer Pydantic models ready for `crud.create_dataset()` and `crud.create_relationship()`.

Imports use the clean Option B paths:
```python
from app.models import Dataset, Field, Relationship
from app.schemas import DatasetCreate, RelationshipCreate
```

**Type mapping table:**

| Snowflake Type | SynthLayer Type |
|----------------|---------------|
| `NUMBER`, `INT`, `INTEGER`, `BIGINT` | `INTEGER` |
| `FLOAT`, `DOUBLE`, `REAL` | `FLOAT` |
| `NUMBER(p,s)` where s > 0 | `DECIMAL(p,s)` |
| `VARCHAR`, `TEXT`, `STRING`, `CHAR` | `VARCHAR` |
| `BOOLEAN` | `BOOLEAN` |
| `DATE` | `DATE` |
| `TIMESTAMP`, `TIMESTAMP_NTZ`, `TIMESTAMP_TZ`, `TIMESTAMP_LTZ`, `DATETIME` | `TIMESTAMP` |
| `VARIANT`, `OBJECT`, `ARRAY` | `JSON` |
| `BINARY`, `VARBINARY` | `BINARY` |
| Anything else | `VARCHAR` (fallback) |

**Transformer must:**
- Accept a list of `(TableInfo, list[FieldInfo])` tuples → produce one `DatasetCreate` per table
- Accept a list of `InferredRelationship` objects → produce one `RelationshipCreate` per relationship
- Map relationship handles as: `col-{source_column}-source` / `col-{target_column}-target`
- Store `confidence` score in `RelationshipCreate.metadata` as `{"confidence": 0.42, "inferred": true}`
- Set `position_x`, `position_y` to `0.0` — frontend will auto-layout after import
- Infer dataset `type`: `"fact"` if name starts with `fct_`, `"dimension"` if starts with `dim_`, otherwise `"view"`

---

### 5. `app/schemas/connector.py` — New Schemas

**Option B location:** `app/schemas/connector.py` (not `schemas.py` — that file is being split by domain).  
All connector schemas are re-exported via `app/schemas/__init__.py`.

Add these Pydantic models:

```python
class SnowflakeCredentials(BaseModel):
    account: str
    user: str
    password: str
    warehouse: str
    role: str | None = None
    database: str | None = None

class TableSelector(BaseModel):
    database: str
    schema_name: str          # avoid shadowing Python's `schema`
    tables: list[str]         # list of table names to import

class SnowflakeTestResponse(BaseModel):
    success: bool
    message: str
    databases: list[str] | None = None

class SchemaTreeNode(BaseModel):
    database: str
    schemas: dict[str, list[TableInfo]]  # schema_name → tables

class IntrospectRequest(BaseModel):
    credentials: SnowflakeCredentials
    database: str
    schema_name: str

class InferRelationshipsRequest(BaseModel):
    credentials: SnowflakeCredentials
    database: str
    schema_name: str
    table_names: list[str]
    lookback_days: int = 30
    min_confidence: float = 0.1

class InferredRelationshipSchema(BaseModel):
    source_table: str
    source_column: str
    target_table: str
    target_column: str
    confidence: float
    sample_query_count: int

class InferRelationshipsResponse(BaseModel):
    relationships: list[InferredRelationshipSchema]
    queries_analysed: int
    lookback_days: int

class ImportRequest(BaseModel):
    credentials: SnowflakeCredentials
    selections: list[TableSelector]
    infer_relationships: bool = True
    min_confidence: float = 0.1
    lookback_days: int = 30

class ImportResponse(BaseModel):
    datasets_created: int
    relationships_created: int
    dataset_ids: list[str]
    warnings: list[str]       # e.g. "Query log access denied, relationships skipped"
```

---

### 5. `app/api/connectors.py` — REST Endpoints

```
POST /api/connectors/snowflake/test
POST /api/connectors/snowflake/introspect
POST /api/connectors/snowflake/import
```

#### `POST /api/connectors/snowflake/test`

- **Body:** `SnowflakeCredentials`
- **Action:** Instantiate `SnowflakeConnector`, call `test_connection()`, call `list_databases()`
- **Returns:** `SnowflakeTestResponse`
- **On failure:** Return `200` with `success: false` and human-readable `message` (not HTTP 500 — the UI needs to show the error inline)

#### `POST /api/connectors/snowflake/introspect`

- **Body:** `IntrospectRequest` (credentials + database + schema)
- **Action:** Call `list_tables()` on the requested database/schema
- **Returns:** List of `TableInfo` objects with `row_count` and `comment`
- **Timeout:** Set connection timeout to 10s, query timeout to 30s

#### `POST /api/connectors/snowflake/infer-relationships`

- **Body:** `InferRelationshipsRequest` (credentials + database + schema + table_names + lookback_days + min_confidence)
- **Action:** Instantiate `SnowflakeRelationshipInferrer`, call `infer_relationships()`
- **Returns:** `InferRelationshipsResponse` — list of `InferredRelationship` with confidence scores
- **Timeout:** 60s — query log fetching can be slow on large accounts
- **Note:** This endpoint is **optional** — the import flow calls it automatically, but it can also be called standalone so the UI can preview inferred relationships before committing

#### `POST /api/connectors/snowflake/import`

- **Body:** `ImportRequest` (credentials + list of `TableSelector` + `infer_relationships: bool = true` + `min_confidence: float = 0.1` + `lookback_days: int = 30`)
- **Action:**
  1. For each selected table, call `connector.describe_table()`
  2. If `infer_relationships=true`, call `inferrer.infer_relationships()` across all selected tables
  3. Run transformer → `DatasetCreate[]` + `RelationshipCreate[]`
  4. In a single DB transaction: `crud.create_dataset()` for each, `crud.create_relationship()` for each inferred edge
  5. Return `ImportResponse`
- **Idempotency:** If a dataset with the same name already exists, skip + add warning to `ImportResponse.warnings`
- **Atomicity:** One SQLAlchemy transaction — rollback everything on any failure

---

### 6. `app/main.py` — Register Router

```python
from app.api import connectors
app.include_router(connectors.router, prefix=settings.api_prefix, tags=["connectors"])
```

---

## Frontend Implementation

### 1. `ConnectorsSidebar.tsx`

- Triggered by a new **"Connect"** button in the bottom toolbar (next to "Add Dataset")
- Slides in from the left as a fixed panel (400px wide)
- Contains a header "Connect a Data Source", a close button, and renders `SnowflakeForm`
- Shows a Snowflake logo/icon prominently

### 2. `SnowflakeForm.tsx`

Fields (all required unless noted):

| Field | Input Type | Placeholder |
|-------|-----------|-------------|
| Account | text | `myorg-myaccount.snowflakecomputing.com` |
| Username | text | `data_engineer` |
| Password | password | `••••••••` |
| Warehouse | text | `COMPUTE_WH` |
| Role | text (optional) | `SYSADMIN` |
| Database | text (optional) | `ANALYTICS` |

- **"Test Connection"** button calls `POST /api/connectors/snowflake/test`
- Shows inline success (green checkmark + "Connected ✓") or error (red message)
- On success, shows a database selector dropdown populated from `test` response's `databases` list
- **"Browse Schema"** button becomes active after successful test; calls introspect

### 3. `SchemaPreview.tsx`

- Collapsible tree: Database → Schema → Tables
- Each table row shows: table name, row count (formatted as `1.2M`, `500K`, etc.), comment if present
- Checkbox on each table for selection
- "Select All" / "Deselect All" per schema
- Selected count shown at bottom: `3 tables selected`

### 4. `ImportConfirmDialog.tsx`

- Modal dialog summarizing what will be imported
- Lists selected tables and estimated field counts
- Warns if any table has no PK detected
- **"Import to Canvas"** button calls `POST /api/connectors/snowflake/import`
- On success: closes sidebar, displays toast "Imported 3 datasets successfully", triggers auto-layout
- On partial success: shows warnings inline before closing

### 5. `useSnowflakeIntrospect.ts`

```typescript
interface UseSnowflakeIntrospect {
  testConnection: (creds: SnowflakeCredentials) => Promise<TestResult>;
  introspect: (creds: SnowflakeCredentials, database: string, schema: string) => Promise<TableInfo[]>;
  importTables: (creds: SnowflakeCredentials, selections: TableSelector[]) => Promise<ImportResult>;
  isLoading: boolean;
  error: string | null;
}
```

- All three functions update `isLoading` and `error` state
- Credentials are held in component state only — never stored in Zustand or localStorage

---

## Security Requirements

| Requirement | Detail |
|-------------|--------|
| No credential persistence | Credentials exist only in React component state and the HTTP request body. They are never written to SQLite, localStorage, or any log. |
| HTTPS only in production | Backend must enforce HTTPS when `ENV=production` |
| Read-only Snowflake role | Document that users should create a dedicated read-only Snowflake role for SynthLayer (include example SQL in README) |
| No write-back | The connector and inferrer only ever read from `INFORMATION_SCHEMA` and `QUERY_HISTORY` — never execute arbitrary SQL or mutate Snowflake data |
| Connection cleanup | All Snowflake connections must be closed in `finally` blocks |
| Query log access optional | If the user's role lacks `SNOWFLAKE.ACCOUNT_USAGE` access, `infer_relationships` is skipped gracefully with a warning — import still succeeds |
| No SQL logging | Fetched query texts from `QUERY_HISTORY` must not be logged — they may contain sensitive literal values |

**Recommended Snowflake role setup (document in README):**
```sql
CREATE ROLE SYNTHLAYER_READER;
GRANT USAGE ON WAREHOUSE COMPUTE_WH TO ROLE SYNTHLAYER_READER;
GRANT USAGE ON DATABASE ANALYTICS TO ROLE SYNTHLAYER_READER;
GRANT USAGE ON ALL SCHEMAS IN DATABASE ANALYTICS TO ROLE SYNTHLAYER_READER;
GRANT REFERENCES ON ALL TABLES IN DATABASE ANALYTICS TO ROLE SYNTHLAYER_READER;

-- Optional: grant query log access for relationship inference
-- Requires ACCOUNTADMIN to grant to SYNTHLAYER_READER
GRANT IMPORTED PRIVILEGES ON DATABASE SNOWFLAKE TO ROLE SYNTHLAYER_READER;
```

> **Note for README:** The `SNOWFLAKE` database grant enables `ACCOUNT_USAGE.QUERY_HISTORY` access for relationship inference. Without it, SynthLayer imports schema only — no relationships will be inferred. This is always optional and can be added later.

---

## Error Handling

| Error Scenario | Backend Response | Frontend Behavior |
|----------------|-----------------|-------------------|
| Wrong credentials | `{success: false, message: "Incorrect username or password"}` | Red inline error on form |
| Account not found | `{success: false, message: "Account 'xyz' not found"}` | Red inline error |
| Warehouse suspended | `{success: false, message: "Warehouse COMPUTE_WH is suspended. Resume it first."}` | Red inline error |
| Network timeout | HTTP 504 | "Connection timed out. Check your account identifier." toast |
| Import partial failure | `{warnings: ["Table X has no PK"]}` | Yellow warning list before closing |
| Duplicate import | Skip + add to `warnings` | Show "Already imported: dim_users" in warning list |

---

## Data Flow Diagram

```
User fills SnowflakeForm
        │
        ▼
POST /api/connectors/snowflake/test
        │ success + available databases
        ▼
User selects database → schema
        │
        ▼
POST /api/connectors/snowflake/introspect
        │ list of TableInfo (name, row_count, comment)
        ▼
User selects tables → clicks "Import"
        │
        ▼
POST /api/connectors/snowflake/import
        │
        ├─► SnowflakeConnector.describe_table() × N      [schema layer]
        │         └── INFORMATION_SCHEMA.COLUMNS
        │
        ├─► SnowflakeRelationshipInferrer                 [inference layer]
        │         ├── fetch_query_logs()
        │         │     └── SNOWFLAKE.ACCOUNT_USAGE.QUERY_HISTORY
        │         ├── parse JOINs with sqlglot
        │         └── score by JOIN frequency → InferredRelationship[]
        │
        ├─► transformer.py
        │         ├── FieldInfo[] → FieldSchema[] (type mapping)
        │         ├── TableInfo[] → DatasetCreate[]
        │         └── InferredRelationship[] → RelationshipCreate[]
        │
        └─► Single DB transaction
              ├── crud.create_dataset() × N
              └── crud.create_relationship() × M
                        │
                        ▼
             SQLite (datasets, fields, relationships)
                        │
                        ▼
           Frontend: nodes appear on canvas
           Auto-layout triggered
           Toast: "Imported N datasets, M relationships inferred"
```

---

## Testing Requirements

### Backend Unit Tests (`tests/connectors/`)

**Transformer tests** (`test_snowflake_transformer.py`)
- [ ] All Snowflake → SynthLayer type mappings with mock `FieldInfo` objects
- [ ] Dataset type inference (`fct_` → `fact`, `dim_` → `dimension`, other → `view`)
- [ ] `InferredRelationship` → `RelationshipCreate` with correct handle format and confidence in metadata

**Inferrer tests** (`test_snowflake_inferrer.py`)
- [ ] `infer_relationships()` with mock SQL strings: correctly extracts `table.col = table.col` JOIN patterns
- [ ] Confidence scoring: JOIN seen 3/10 queries → confidence 0.30
- [ ] Deduplication: bidirectional JOIN (A→B and B→A) collapses into single highest-confidence edge
- [ ] `min_confidence` filter: joins below threshold are excluded
- [ ] Graceful handling of unparseable SQL (malformed query skipped, no exception raised)
- [ ] Tables not in `table_names` filter list are excluded from results

**API endpoint tests** (`test_connectors_api.py`)
- [ ] `/test` — mock `SnowflakeConnector`: success path returns databases list
- [ ] `/test` — mock raises `ConnectorError`: returns `{success: false, message: ...}` not HTTP 500
- [ ] `/import` — idempotent: duplicate table name skipped, warning in response
- [ ] `/import` — `infer_relationships=false`: inferrer never called
- [ ] `/import` — inferrer raises permission error (no ACCOUNT_USAGE access): import still succeeds with warning

### Frontend Tests (`frontend/src/components/connectors/`)

- [ ] `SnowflakeForm` — all fields render, "Browse Schema" disabled until test passes
- [ ] `SchemaPreview` — checkbox selection updates count, "Select All" works per schema
- [ ] `ImportConfirmDialog` — shows inferred relationship count, disables button while loading

### Integration Test (manual)

- [ ] Connect to Snowflake trial account (`SNOWFLAKE_SAMPLE_DATA.TPCH_SF1` — pre-loaded on all accounts)
- [ ] Import: `ORDERS`, `LINEITEM`, `CUSTOMER`, `NATION`, `REGION`, `PART`, `PARTSUPP`, `SUPPLIER`
- [ ] Verify all 8 tables appear as Dataset nodes on canvas
- [ ] Verify inferred relationships appear as edges (TPCH has well-known JOIN patterns in Snowflake's own sample queries)
- [ ] Verify edge confidence scores visible on hover (tooltip: `Inferred — 42% of sampled queries`)
- [ ] Verify auto-layout arranges graph cleanly after import

---

## Acceptance Criteria (Definition of Done)

- [ ] All backend unit tests pass (`uv run pytest tests/connectors/`)
- [ ] No Snowflake credentials appear in any log output
- [ ] `GET /api/export/osi` includes imported datasets with correct field types
- [ ] Imported datasets can be edited (metadata enrichment) after import
- [ ] `DELETE /api/datasets/{id}` correctly removes imported datasets
- [ ] Frontend builds without TypeScript errors (`npm run build`)
- [ ] The "Connect" button and sidebar are accessible (keyboard-navigable, ARIA labels)

---

## Out of Scope for Phase 2

- Key-pair / SSO / OAuth authentication for Snowflake
- Incremental schema sync (detect added/dropped columns and update existing nodes)
- BigQuery, Postgres, Redshift connectors (abstraction is ready; implementations deferred)
- Writing data back to Snowflake
- Query execution or data preview ("Show 10 rows")
- Scheduled auto-refresh of imported schema
- Streaming query log analysis (real-time relationship updates as new queries run)
- UI to manually override or reject inferred relationships
