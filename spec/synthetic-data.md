# SynthLayer – Synthetic Data Generation Spec

**Phase:** 3  
**Feature:** Synthetic Data Generation  
**Status:** Ready for implementation

---

## Overview

SynthLayer users import real Snowflake tables as semantic datasets. This feature extends the Snowflake connector to allow users to generate **realistic, privacy-safe synthetic data** for any set of imported datasets — directly from the SynthLayer canvas.

Synthetic data is generated using the [SDV (Synthetic Data Vault)](https://github.com/sdv-dev/SDV) library. SDV is chosen because it:

- Models the **statistical distribution** of individual columns (value ranges, frequencies, nullability, cardinality)
- Preserves **multi-table relationships** (primary key → foreign key referential integrity) via its `HMASynthesizer` (Hierarchical Modeling Algorithm)
- Produces data that passes basic statistical similarity checks
- Is open-source, actively maintained, and Python-native — fits directly into the existing FastAPI/Python backend

The generated synthetic data can be:
1. **Downloaded** as CSV files (one per table)
2. **Exported** as a JSON payload (for testing pipelines)
3. *(Future)* Written back to a user-specified Snowflake schema

This is a **non-destructive, read-only-first** feature. SynthLayer never writes to the source Snowflake environment unless explicitly configured (out of scope for Phase 3).

### User Story

> As a data engineer, I want to generate realistic synthetic data for my imported datasets so that I can share safe test data with my team, seed development environments, and build integration tests — without exposing production data.

### Success Criteria

- [ ] User can select one or more imported datasets for synthetic data generation
- [ ] Synthetic data mirrors the statistical distribution of the real data (verified by SDV's diagnostic report)
- [ ] Multi-table referential integrity is preserved — foreign key values in child tables always exist in parent tables
- [ ] User can configure how many rows to generate per table
- [ ] Synthetic data is downloadable as a ZIP of CSV files
- [ ] The generation pipeline is asynchronous — the UI shows progress and does not time out
- [ ] No real data values are returned to the frontend (PII/sensitive values must not leak through)

---

## Folder & File Changes

### Backend

```
backend/
└── app/
    ├── connectors/
    │   └── snowflake/
    │       ├── profiler.py          [NEW] SnowflakeProfiler — aggregate statistics over full table
    │       ├── sampler.py           [NEW] SnowflakeSampler — fetches representative row sample
    │       └── synthesizer.py       [NEW] SnowflakeSynthesizer — wraps SDV HMASynthesizer
    ├── api/
    │   └── synthetic.py             [NEW] /api/synthetic REST endpoints
    ├── schemas/
    │   └── synthetic.py             [NEW] Pydantic request/response schemas for synthetic feature
    ├── core/
    │   └── jobs.py                  [NEW] In-memory async job tracker (JobStore)
    └── main.py                      [MODIFY] Register synthetic router
```

### SDV Dependency

Add to `pyproject.toml` under the `connectors` optional dependency group:

```toml
[project.optional-dependencies]
connectors = [
    "snowflake-connector-python>=3.0",
    "sqlglot==29.0.1",
    "sdv>=1.12",          # Synthetic Data Vault — HMASynthesizer + diagnostics
    "pandas>=2.0",        # SDV requires pandas DataFrames as input/output
]
```

> **Note:** `sdv>=1.12` is the current stable release that includes `HMASynthesizer`. It transitively installs `ctgan`, `copulas`, and `rdt` — all open-source SDV ecosystem packages.

---

## Key Concepts

### How SDV Generates Multi-Table Synthetic Data

SDV's `HMASynthesizer` models the **relational structure** of a dataset family:

1. A **metadata schema** (`MultiTableMetadata`) is declared, describing each table's columns (type, sdtype) and the PK→FK relationships between them.
2. SDV trains a **generative model per table** that captures the statistical fingerprint of each column.
3. For child tables (those with a FK), SDV models the **number of child rows per parent row** as a separate distribution — so the fan-out ratio is also preserved.
4. During synthesis, SDV generates parent rows first, then child rows, ensuring FK values always refer to real generated parent PKs.

This means a `dim_users → fct_orders` relationship with an average of 3.2 orders per user will generate synthetic data with approximately the same fan-out.

### Data Profiling Strategy (Why Sampling Alone Is Insufficient)

SDV **does** profile data internally — but only from the rows passed to it. A 10k-row sample is a statistical estimate of the full table, not the truth. Three categories of blind spots arise:

| Blind Spot | Concrete Example | Impact on Synthesis |
|---|---|---|
| **Low-frequency categories absent from sample** | `country = "Maldives"` = 0.001% of rows → never in a 10k sample | Synthetic data never produces this value |
| **True numerical bounds unsampled** | Real `age` range: 0–121, sample captures: 18–89 | SDV generates values outside real domain |
| **sdtype mis-classification on sample cardinality** | Column has 10M distinct UUIDs; sample shows 10k unique values | Wrong model selected; possible PII leakage |
| **Null rate deviation** | True null rate = 40%, sample happens to show 35% | Synthetic null rate is inaccurate |

The fix is a **two-phase approach**:
1. **Profile phase** (`SnowflakeProfiler`): run lightweight aggregate SQL queries against the **full table** to collect exact statistics — cardinality, null rate, min, max, mean, stddev, top-N categories. These are metadata only — no rows leave Snowflake.
2. **Sample phase** (`SnowflakeSampler`): fetch a representative row sample for SDV to train on.

The profile statistics are then used to configure `MultiTableMetadata` column properties and `sdv.constraints`, so SDV's model is grounded in full-table truth rather than sample-derived estimates.

### Data Sampling Strategy

SDV needs real rows to train on. The `SnowflakeSampler` fetches a sample of real rows from Snowflake:

- Default sample: **10,000 rows per table** (configurable via `sample_rows`)
- Uses `SELECT * FROM table TABLESAMPLE SYSTEM (N)` where N is a percentage tuned to approximate the requested row count
- If the table has fewer rows than the sample size, all rows are fetched
- The sampled data is loaded into a `pandas.DataFrame` and passed directly to SDV — it is **never persisted to disk or the database**

---

## Backend Implementation

### 1. `app/connectors/snowflake/profiler.py` — SnowflakeProfiler

Runs aggregate SQL queries against the **full Snowflake table** (no row data leaves Snowflake) to collect the exact statistical profile that will configure SDV's metadata and constraints. This is a fast, read-only metadata query — not a table scan of actual row values.

```python
from dataclasses import dataclass, field
from app.connectors.snowflake.client import SnowflakeConfig

@dataclass
class ColumnProfile:
    column_name: str
    data_type: str               # SynthLayer field type (e.g. "INTEGER", "VARCHAR")
    total_rows: int
    null_count: int
    null_rate: float             # null_count / total_rows
    distinct_count: int          # COUNT(DISTINCT column) over full table
    cardinality_ratio: float     # distinct_count / total_rows  (1.0 = all unique)
    # For numerical columns:
    min_value: float | None = None
    max_value: float | None = None
    mean_value: float | None = None
    stddev_value: float | None = None
    # For categorical columns (VARCHAR with low cardinality):
    top_categories: list[str] = field(default_factory=list)  # top-20 most frequent values
    top_category_freqs: list[float] = field(default_factory=list)  # matching frequencies (0–1)
    # For datetime columns:
    min_datetime: str | None = None   # ISO 8601
    max_datetime: str | None = None

@dataclass
class TableProfile:
    table_name: str
    schema_name: str
    database: str
    total_rows: int
    columns: list[ColumnProfile]

class SnowflakeProfiler:
    def __init__(self, config: SnowflakeConfig): ...

    def profile_table(
        self,
        database: str,
        schema: str,
        table: str,
    ) -> TableProfile:
        """
        Run aggregate queries against the full table to collect:
          - Row count
          - Per-column: null_count, distinct_count, min, max, mean, stddev
          - Per low-cardinality column: top-20 category values + frequencies
        No row data is returned — only aggregate statistics.
        Raises ConnectorError on failure.
        """
        ...

    def profile_tables(
        self,
        database: str,
        schema: str,
        table_names: list[str],
    ) -> list[TableProfile]:
        """Convenience method: profile all listed tables sequentially."""
        ...
```

**Profiling SQL (executed per column, batched into a single multi-agg query):**

```sql
-- Universal aggregates (all column types)
SELECT
    COUNT(*)                                     AS total_rows,
    COUNT_IF({col} IS NULL)                      AS null_count,
    COUNT(DISTINCT {col})                        AS distinct_count
FROM {database}.{schema}.{table}
```

```sql
-- Numerical columns (INTEGER, FLOAT, DECIMAL)
SELECT
    MIN({col})    AS min_value,
    MAX({col})    AS max_value,
    AVG({col})    AS mean_value,
    STDDEV({col}) AS stddev_value
FROM {database}.{schema}.{table}
```

```sql
-- Datetime columns (DATE, TIMESTAMP)
SELECT
    MIN({col})::VARCHAR AS min_datetime,
    MAX({col})::VARCHAR AS max_datetime
FROM {database}.{schema}.{table}
```

```sql
-- Low-cardinality VARCHAR columns (distinct_count ≤ 500 — detected from universal pass)
SELECT {col}, COUNT(*) AS freq
FROM {database}.{schema}.{table}
GROUP BY {col}
ORDER BY freq DESC
LIMIT 20
```

> **Cardinality thresholds used to assign sdtype:**
>
> | `cardinality_ratio` | `distinct_count` | Assigned SDV sdtype |
> |---|---|---|
> | Any | = total_rows and type is UUID/INTEGER | `id` (treated as PK candidate even if not declared) |
> | ≤ 0.05 | ≤ 500 distinct | `categorical` — top-N frequencies fed as constraints |
> | > 0.05 and < 1.0 | > 500 distinct | `text` — TextSynthesizer, no real values emitted |
> | = 1.0 | = total_rows (non-numeric) | `text` — fully unique, treat as opaque identifier |
>
> This replaces the previous heuristic of "≤50 unique values in the sample" which was unreliable.

**How the profile feeds into SDV:**

| Profile field | SDV configuration action |
|---|---|
| `null_rate` | Set `sdv.constraints.FixedNullRatio(column, null_rate)` or pass `null_frequency` to metadata |
| `min_value` / `max_value` (numerical) | Add `sdv.constraints.ScalarRange(column, low=min, high=max)` |
| `min_datetime` / `max_datetime` | Set `datetime_format` and supply range constraint in metadata |
| `cardinality_ratio` | Determine `sdtype` (`categorical` vs `text`) with full-table truth |
| `top_categories` + `top_category_freqs` | Validate post-generation: SDV should reproduce top-category distribution |
| `stddev_value` | Used as a quality sanity check: synthetic column stddev should be within 20% of real |

---

### 2. `app/connectors/snowflake/sampler.py` — SnowflakeSampler

Fetches a real data sample from Snowflake for SDV training. The sample is held in memory during generation and discarded immediately afterward.

```python
from dataclasses import dataclass
import pandas as pd
from app.connectors.snowflake.client import SnowflakeConfig, SnowflakeConnector

@dataclass
class TableSample:
    table_name: str
    schema_name: str
    database: str
    data: pd.DataFrame      # real rows — in-memory only, never persisted

class SnowflakeSampler:
    def __init__(self, config: SnowflakeConfig): ...

    def sample_table(
        self,
        database: str,
        schema: str,
        table: str,
        max_rows: int = 10_000,
    ) -> TableSample:
        """
        Fetch up to max_rows rows from the given table using TABLESAMPLE.
        Returns a TableSample with a pandas DataFrame.
        Raises ConnectorError on failure.
        """
        ...

    def sample_tables(
        self,
        database: str,
        schema: str,
        table_names: list[str],
        max_rows: int = 10_000,
    ) -> list[TableSample]:
        """Convenience method: sample all listed tables. Runs sequentially."""
        ...
```

**Sampling SQL:**
```sql
-- Attempt TABLESAMPLE first for efficiency on large tables
SELECT *
FROM {database}.{schema}.{table}
TABLESAMPLE SYSTEM ({pct})
LIMIT {max_rows}
```

Where `pct` is estimated as `min((max_rows / estimated_row_count) * 100, 100)`. If `TABLESAMPLE` produces fewer rows than desired (due to statistical sampling variance), fall back to:

```sql
SELECT * FROM {database}.{schema}.{table}
ORDER BY RANDOM()
LIMIT {max_rows}
```

> **Privacy note:** The raw `TableSample.data` DataFrame contains real production values. It must be:
> - Held only in process memory during the synthesis job
> - Discarded (dereferenced) immediately after SDV training completes
> - Never logged, serialized, or returned to the frontend

---

### 2. `app/connectors/snowflake/synthesizer.py` — SnowflakeSynthesizer

Wraps SDV's `HMASynthesizer` with domain-specific logic: building the `MultiTableMetadata` from SynthLayer's relational models, training, and generating.

```python
from sdv.metadata import MultiTableMetadata
from sdv.multi_table import HMASynthesizer
import pandas as pd
from app.connectors.snowflake.sampler import TableSample
from app.models import Dataset, Relationship

class SynthesisResult:
    tables: dict[str, pd.DataFrame]   # table_name → synthetic DataFrame
    quality_score: float               # 0–100 from SDV QualityReport
    diagnostic_warnings: list[str]     # any SDV diagnostic messages

class SnowflakeSynthesizer:
    def __init__(
        self,
        datasets: list[Dataset],
        relationships: list[Relationship],
        profiles: list[TableProfile],           # ← NEW: full-table statistics from profiler
    ):
        """
        datasets: SynthLayer Dataset ORM objects (for column metadata)
        relationships: SynthLayer Relationship ORM objects (for PK→FK edges)
        profiles: TableProfile objects from SnowflakeProfiler (full-table aggregate stats)
        """
        self._metadata, self._constraints = self._build_metadata(
            datasets, relationships, profiles
        )

    def _build_metadata(
        self,
        datasets: list[Dataset],
        relationships: list[Relationship],
        profiles: list[TableProfile],
    ) -> tuple[MultiTableMetadata, list]:
        """
        Translates SynthLayer Dataset + Relationship models + full-table profiles into
        an SDV MultiTableMetadata object AND a list of sdv.constraints.

        sdtype assignment uses profile.cardinality_ratio (full-table truth):
          INTEGER / BIGINT                         → "numerical"
          FLOAT / DECIMAL                          → "numerical"
          VARCHAR, cardinality_ratio ≤ 0.05        → "categorical"
          VARCHAR, cardinality_ratio > 0.05        → "text"
          BOOLEAN                                  → "boolean"
          DATE                                     → "datetime" (format="%Y-%m-%d")
          TIMESTAMP / DATETIME                     → "datetime" (format="%Y-%m-%d %H:%M:%S")
          JSON / BINARY                            → "categorical" (opaque)

        Constraints added from profile:
          numerical columns  → ScalarRange(low=min_value, high=max_value)
          datetime columns   → range encoded into metadata min/max
          nullable columns   → null_rate passed to column metadata

        PK/FK mapping:
          Field.is_primary_key=True → metadata.set_primary_key(table, column)
          Relationship (source→target via source_handle col) → metadata.add_relationship(...)
        """
        ...

    def train(self, samples: list[TableSample]) -> None:
        """
        Instantiate and fit HMASynthesizer on the provided real data samples.
        Training time is proportional to sample size and number of tables.
        Blocks until complete (run in a background thread via the job system).
        """
        data = {s.table_name: s.data for s in samples}
        self._synthesizer = HMASynthesizer(self._metadata)
        self._synthesizer.fit(data)

    def generate(self, scale: float = 1.0) -> SynthesisResult:
        """
        Generate synthetic data at the requested scale relative to training set size.
        scale=1.0 → same number of rows as training sample
        scale=2.0 → twice as many rows
        scale=0.1 → 10% of training rows

        Returns SynthesisResult with DataFrames, a quality score, and any warnings.
        Runs SDV QualityReport internally to compute the score.
        """
        ...
```

**SDV MultiTableMetadata construction example** (illustrative, not literal code):

```python
metadata = MultiTableMetadata()

for dataset in datasets:
    metadata.add_table(dataset.name)
    for field in dataset.fields:
        sdtype = _map_sdtype(field.data_type)
        metadata.add_column(dataset.name, field.name, sdtype=sdtype)
    pk = next((f.name for f in dataset.fields if f.is_primary_key), None)
    if pk:
        metadata.set_primary_key(dataset.name, pk)

for rel in relationships:
    parent_col = _parse_handle_column(rel.source_handle)  # "col-user_id-source" → "user_id"
    child_col  = _parse_handle_column(rel.target_handle)  # "col-user_id-target" → "user_id"
    metadata.add_relationship(
        parent_table_name=rel.source_id,   # resolved to dataset name
        parent_primary_key=parent_col,
        child_table_name=rel.target_id,
        child_foreign_key=child_col,
    )
```

**SDV Quality Report:**

After generation, run `sdv.evaluation.multi_table.evaluate_quality()` to produce:
- A **quality score** (0–100): how closely synthetic distributions match the real data
- **Per-column scores**: flagged columns where synthesis was poor (e.g., sparse data, unusual types)

The quality score and per-column warnings are returned in `SynthesisResult` and exposed in the API response. They are surfaced in the UI as a post-generation summary.

---

### 3. `app/core/jobs.py` — Async Job Tracker

Synthesis can take 30–300 seconds for large tables. A lightweight in-process job store tracks background jobs started with `asyncio` + `ThreadPoolExecutor` (SDV is CPU-bound and uses non-async code).

```python
import uuid
from dataclasses import dataclass, field
from enum import Enum
from datetime import datetime
from typing import Any

class JobStatus(str, Enum):
    PENDING   = "pending"
    RUNNING   = "running"
    DONE      = "done"
    FAILED    = "failed"

@dataclass
class Job:
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    status: JobStatus = JobStatus.PENDING
    created_at: datetime = field(default_factory=datetime.utcnow)
    updated_at: datetime = field(default_factory=datetime.utcnow)
    progress_message: str = ""
    result: Any = None          # SynthesisResult when done
    error: str | None = None    # error message when failed

class JobStore:
    """Thread-safe in-memory store for background synthesis jobs."""
    _jobs: dict[str, Job] = {}

    def create(self) -> Job: ...
    def get(self, job_id: str) -> Job | None: ...
    def update(self, job_id: str, **kwargs) -> None: ...

# Singleton, module-level
job_store = JobStore()
```

> **Scope note:** This is an in-process store only. If the backend restarts, jobs are lost. This is acceptable for Phase 3 (single-user, local deployment). A persistent job queue (e.g., Celery + Redis) is deferred to a future phase.

---

### 4. `app/schemas/synthetic.py` — Request / Response Schemas

All schemas are re-exported via `app/schemas/__init__.py`.

```python
from pydantic import BaseModel, Field

class TableSynthesisConfig(BaseModel):
    dataset_id: str             # SynthLayer Dataset UUID
    table_name: str             # Snowflake table name
    sample_rows: int = 10_000   # rows to fetch for SDV training
    output_rows: int | None = None  # rows to generate; if None, matches sample_rows

class SynthesisRequest(BaseModel):
    credentials: SnowflakeCredentials   # re-used from connector schemas
    database: str
    schema_name: str
    tables: list[TableSynthesisConfig]
    preserve_relationships: bool = True  # use HMASynthesizer (multi-table) vs GaussianCopula (single-table)
    scale: float = Field(1.0, gt=0, le=10.0)  # multiplier relative to sample size

class SynthesisJobResponse(BaseModel):
    job_id: str
    status: str                 # "pending" | "running" | "done" | "failed"
    message: str

class SynthesisStatusResponse(BaseModel):
    job_id: str
    status: str
    progress_message: str
    quality_score: float | None = None          # 0–100, available when done
    diagnostic_warnings: list[str] = []
    download_url: str | None = None             # available when done
    error: str | None = None                    # available when failed

class SynthesisDownloadResponse(BaseModel):
    """Not a JSON response — endpoint returns application/zip"""
    pass
```

---

### 5. `app/api/synthetic.py` — REST Endpoints

```
POST   /api/synthetic/generate         → kick off async generation job
GET    /api/synthetic/jobs/{job_id}    → poll job status + quality score
GET    /api/synthetic/jobs/{job_id}/download  → stream ZIP of CSVs
```

#### `POST /api/synthetic/generate`

- **Body:** `SynthesisRequest`
- **Action:**
  1. Validate that all `dataset_id` values exist in the DB and resolve their `Dataset` + `Field` ORM objects
  2. Validate that `preserve_relationships=true` requires at least one `Relationship` edge connecting the selected tables; if no relationships exist and flag is true, downgrade to single-table mode with a warning
  3. Create a `Job` in `job_store`, return `job_id` immediately (HTTP 202 Accepted)
  4. Submit the synthesis pipeline to `ThreadPoolExecutor`:
     - **`SnowflakeProfiler.profile_tables()`** — run aggregate queries against full tables (new step)
     - `SnowflakeSampler.sample_tables()` — fetch representative row sample
     - `SnowflakeSynthesizer(datasets, relationships, profiles)` — build metadata + constraints from profile
     - `SnowflakeSynthesizer.train(samples)` — fit SDV model on sample rows
     - `SnowflakeSynthesizer.generate(scale)` — produce synthetic DataFrames
     - Serialize to in-memory ZIP of CSVs
     - Store ZIP bytes on `Job.result`; update `Job.status = DONE`
  5. On any exception: set `Job.status = FAILED`, `Job.error = str(e)`
- **Returns:** `SynthesisJobResponse` with `job_id, status="pending"`

#### `GET /api/synthetic/jobs/{job_id}`

- **Action:** Look up `job_store.get(job_id)`; return 404 if not found
- **Returns:** `SynthesisStatusResponse`
  - `status = "running"`: includes `progress_message` (e.g., `"Sampling dim_users (1/3)..."`)
  - `status = "done"`: includes `quality_score`, `diagnostic_warnings`, `download_url`
  - `status = "failed"`: includes `error`

#### `GET /api/synthetic/jobs/{job_id}/download`

- **Action:** Look up job; if `status != "done"`, return HTTP 409 (Conflict). Stream the in-memory ZIP bytes.
- **Returns:** `application/zip` response with `Content-Disposition: attachment; filename="synthetic_data_{job_id}.zip"`
- **Security:** The ZIP contains only synthetic data. Real sample DataFrames must be explicitly deleted (`del samples`) before this response is returned.

---

### 6. `app/main.py` — Register Router

```python
from app.api import synthetic
app.include_router(synthetic.router, prefix=settings.api_prefix, tags=["synthetic"])
```

---

## Distribution Preservation

The following table documents how each SynthLayer column type maps to an SDV `sdtype`. **The sdtype for VARCHAR columns is determined by `ColumnProfile.cardinality_ratio` from the full-table profile — not from sample cardinality.**

| SynthLayer Type | Profile Condition | SDV sdtype | SDV Synthesizer / Transform | Constraints Added |
|---|---|---|---|---|
| `INTEGER` / `BIGINT` | — | `numerical` | GaussianNormalizer | `ScalarRange(min, max)` from profile |
| `FLOAT` / `DECIMAL` | — | `numerical` | GaussianNormalizer | `ScalarRange(min, max)` from profile |
| `VARCHAR` | `cardinality_ratio ≤ 0.05` | `categorical` | FrequencyEncoder | Top-N categories validated post-synthesis |
| `VARCHAR` | `cardinality_ratio > 0.05` | `text` | SDV TextSynthesizer | None — fabricated strings only |
| `BOOLEAN` | — | `boolean` | LabelEncoder | Null rate from profile |
| `DATE` | — | `datetime` | UnixTimestampEncoder | Date range from `min_datetime`/`max_datetime` |
| `TIMESTAMP` | — | `datetime` | UnixTimestampEncoder | Datetime range from profile |
| `JSON` / `BINARY` | — | `categorical` | FrequencyEncoder | Treated as opaque string |

> **High-cardinality columns** (email, name, address, UUID): `cardinality_ratio` close to 1.0 → `text` sdtype → SDV TextSynthesizer produces entirely fabricated strings. No real PII appears in output. This determination is now made from full-table `COUNT DISTINCT` rather than sample-based guessing.

### SDV Constraints Applied from Profile

For each `ColumnProfile`, the synthesizer applies the following SDV constraints:

```python
from sdv.constraints import ScalarRange, FixedNullRatio

# For each numerical column with a known range:
constraints.append(
    ScalarRange(
        low_column_name="age",
        high_column_name=None,
        strict_boundaries=False,
    )
    # ← SDV 1.x ScalarRange pins the column to [min_value, max_value]
    # Configured via metadata column 'min_value' / 'max_value' properties
)

# For nullable columns:
# null_frequency is passed directly in MultiTableMetadata column config
metadata.update_column(
    table_name=table,
    column_name=col,
    null_frequency=profile.null_rate,
)
```

---

## Multi-Table Relationship Preservation

When `preserve_relationships=true`, the synthesis pipeline uses `HMASynthesizer` in multi-table mode:

```
Training data:
  dim_users   (PK: user_id)                    → 10,000 rows sampled
  fct_orders  (FK: user_id → dim_users.user_id) → 32,145 rows sampled

HMASynthesizer learns:
  • per-column stats for dim_users
  • per-column stats for fct_orders
  • fan-out distribution: avg 3.2 orders per user (Poisson-like)
  • conditional distributions: order_amount | user_segment

Synthesis output (scale=1.0):
  dim_users   → 10,000 synthetic rows with fresh UUIDs for user_id
  fct_orders  → ~32,000 synthetic rows where every FK user_id
                exists in the synthetic dim_users table
```

**Relationship graph traversal order:**

For multi-table synthesis, tables must be processed parent-first. The synthesizer resolves a topological sort of the relationship graph before training:

```
1. Build a directed graph: source_dataset → target_dataset (FK direction)
2. Topologically sort (Kahn's algorithm)
3. Pass sorted table order to SDV — parent tables are fitted first
4. If the graph contains a cycle (unusual but possible with self-referential tables),
   fall back to single-table mode per table and log a warning
```

---

## API Design

### Endpoints Summary

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/api/synthetic/generate` | Start an async synthesis job |
| `GET` | `/api/synthetic/jobs/{job_id}` | Poll job status and quality score |
| `GET` | `/api/synthetic/jobs/{job_id}/download` | Download ZIP of synthetic CSVs |

### Async Flow

```
User clicks "Generate Synthetic Data"
        │
        ▼
POST /api/synthetic/generate
        │ 202 Accepted + { job_id }
        ▼
Frontend polls GET /api/synthetic/jobs/{job_id} every 3s
        │
        ├── status="running" → show progress bar + message
        │
        └── status="done"
                │ quality_score + download_url available
                ▼
        GET /api/synthetic/jobs/{job_id}/download
                │ application/zip → browser download
                ▼
        User receives synthetic_data_{job_id}.zip
         ├── dim_users.csv
         ├── fct_orders.csv
         └── ...
```

---

## Frontend Changes

### New UI Components

```
frontend/src/
└── components/
    └── synthetic/
        ├── SyntheticDataPanel.tsx      [NEW] Slide-in panel triggered from context menu
        ├── TableConfigList.tsx         [NEW] Per-table row count configuration
        ├── SynthesisProgressView.tsx   [NEW] Polling progress + quality score display
        └── QualityScoreBadge.tsx       [NEW] Visual badge: score + per-column breakdown
```

### Entry Point

- A **"Generate Synthetic Data"** option is added to the right-click context menu on any `DatasetNode`
- If the right-clicked dataset has relationships to other datasets, all related tables are pre-selected in the panel
- User can deselect tables or adjust row counts per table

### `SyntheticDataPanel.tsx`

A slide-in panel (similar to `ConnectorsSidebar`) showing:
1. **Table list** — each imported dataset selected for synthesis, with editable `output_rows` field
2. **Relationship mode toggle** — "Preserve relationships" checkbox (default: on). Disabled with tooltip if no relationships exist between selected tables.
3. **"Generate"** button → `POST /api/synthetic/generate`

### `SynthesisProgressView.tsx`

Shown after job is started:
- Animated progress bar (indeterminate)
- Live status message polled from `GET /api/synthetic/jobs/{job_id}` every 3 seconds
- On completion: shows `QualityScoreBadge` and a **"Download ZIP"** button

### `QualityScoreBadge.tsx`

- Displays quality score as a colored ring (green ≥ 80, yellow 60–79, red < 60)
- Expandable section showing per-table and per-column diagnostic warnings from SDV
- Tooltip: "Quality score reflects how closely the synthetic data matches real data distributions. Scores above 80 indicate high fidelity."

### New Hook: `useSyntheticData.ts`

```typescript
interface UseSyntheticData {
  startGeneration: (request: SynthesisRequest) => Promise<string>; // returns job_id
  pollJobStatus: (jobId: string) => Promise<SynthesisStatusResponse>;
  downloadResults: (jobId: string) => void;  // triggers browser download
  isGenerating: boolean;
  currentJob: SynthesisStatusResponse | null;
  error: string | null;
}
```

---

## Privacy & Security Requirements

| Requirement | Detail |
|-------------|--------|
| No real data in API responses | The `/generate` and `/jobs/{id}` endpoints return only metadata. Real sampled rows are never serialized to JSON. |
| Real data in-memory only | `TableSample.data` DataFrames live only in Python process memory during the synthesis job. They must be explicitly deleted (`del samples`) after `synthesizer.train()` completes. |
| No real data in ZIP | The download ZIP contains only SDV-generated rows. Verified by the fact that synthesizer output is from `synthesizer.sample()`, not from the raw sample DataFrames. |
| No credential persistence | `SnowflakeCredentials` in `SynthesisRequest` follow the same rules as the import connector — never written to DB or logs. |
| High-cardinality text columns | Columns detected as `text` sdtype are synthesized with SDV TextSynthesizer — no real names, emails, or addresses appear in output. |
| Job result cleanup | After the ZIP is downloaded (or after 1 hour, whichever comes first), `job_store` discards the `Job.result` bytes to free memory. |
| HTTPS only in production | Synthesis endpoints require HTTPS when `ENV=production` (same requirement as connector endpoints). |

---

## Error Handling

| Error Scenario | Backend Response | Frontend Behavior |
|----------------|-----------------|-------------------|
| Dataset not found | HTTP 422 with field errors | Show validation error before submitting |
| Snowflake credentials invalid | Job status → `failed`, error message | Red error in progress view |
| Table has 0 rows | Job status → `failed`, "Table {name} has no rows to sample" | Red error listing the empty table |
| No PK on any table | Job proceeds but `preserve_relationships` is downgraded to `false` with a warning | Yellow warning in progress view |
| Relationship cycle detected | Fall back to per-table single mode, warning issued | Yellow warning per table |
| SDV synthesis error | Job status → `failed`, error message (sanitized — no raw data content) | Red error in progress view |
| Job not found | HTTP 404 | "Session expired. Please regenerate." toast |
| Download before done | HTTP 409 Conflict | "Data not ready yet" inline message |

---

## Testing Requirements

### Backend Unit Tests (`tests/synthetic/`)

**Profiler tests** (`test_profiler.py`)
- [ ] `profile_table()` issues correct aggregate SQL per column type (numerical, varchar, datetime)
- [ ] `ColumnProfile.cardinality_ratio` computed as `distinct_count / total_rows`
- [ ] `ColumnProfile.null_rate` computed as `null_count / total_rows`
- [ ] Low-cardinality VARCHAR (distinct ≤ 500): top categories fetched and populated
- [ ] High-cardinality VARCHAR (distinct > 500): `top_categories` left empty (no frequency query issued)
- [ ] Numerical column: `min_value`, `max_value`, `mean_value`, `stddev_value` populated correctly
- [ ] Datetime column: `min_datetime`, `max_datetime` populated as ISO 8601 strings
- [ ] `ConnectorError` raised on Snowflake failure; original exception not exposed
- [ ] Empty table (0 rows): `total_rows=0`, all numeric stats are `None`, sdtype falls back gracefully

**Sampler tests** (`test_sampler.py`)
- [ ] `sample_table()` with mock Snowflake connection: correct SQL is issued, DataFrame returned
- [ ] Row count falls back to `ORDER BY RANDOM()` when TABLESAMPLE returns fewer rows than threshold
- [ ] `ConnectorError` raised on Snowflake failure; original exception not exposed

**Synthesizer / Metadata builder tests** (`test_synthesizer.py`)
- [ ] SynthLayer `INTEGER` field → SDV `numerical` sdtype
- [ ] SynthLayer `VARCHAR` field with `cardinality_ratio ≤ 0.05` (from profile) → SDV `categorical`
- [ ] SynthLayer `VARCHAR` field with `cardinality_ratio > 0.05` (from profile) → SDV `text`
- [ ] SynthLayer `VARCHAR` field without profile (fallback): uses "≤50 distinct in sample" heuristic
- [ ] SynthLayer `TIMESTAMP` field → SDV `datetime` with correct format
- [ ] PK field → `metadata.set_primary_key()` called correctly
- [ ] Relationship ORM → `metadata.add_relationship()` called with correct parent/child/key mapping
- [ ] `_parse_handle_column("col-user_id-source")` → `"user_id"`
- [ ] Numerical profile with `min_value=0, max_value=121` → `ScalarRange` constraint added
- [ ] Column `null_rate=0.40` from profile → `null_frequency=0.40` set in metadata column config
- [ ] Topological sort: `dim_users` → `fct_orders` → `fct_order_items` sorted correctly
- [ ] Cycle detection: `A → B → A` detected and falls back to single-table mode

**SDV integration (mocked SDV)**
- [ ] `train()` calls `HMASynthesizer.fit()` with correct data dictionary
- [ ] `generate(scale=2.0)` calls `synthesizer.sample(scale=2.0)`
- [ ] After `train()`, the sampled DataFrames are explicitly deleted (memory cleanup verified)
- [ ] Quality check: synthetic `stddev` of numerical columns is within 20% of `profile.stddev_value`

**API endpoint tests** (`test_synthetic_api.py`)
- [ ] `POST /api/synthetic/generate` with valid body → HTTP 202 + `job_id`
- [ ] `POST /api/synthetic/generate` with unknown `dataset_id` → HTTP 422
- [ ] `GET /api/synthetic/jobs/{job_id}` with valid job → correct status shape
- [ ] `GET /api/synthetic/jobs/{nonexistent}` → HTTP 404
- [ ] `GET /api/synthetic/jobs/{job_id}/download` before job done → HTTP 409
- [ ] `GET /api/synthetic/jobs/{job_id}/download` after job done → ZIP with correct file names
- [ ] Verify synthetic CSV in ZIP does not contain any verbatim row from mock training data (spot check)

**Job store tests** (`test_jobs.py`)
- [ ] `JobStore.create()` returns a unique `job_id`
- [ ] `JobStore.update()` is thread-safe (concurrent writes from ThreadPoolExecutor)
- [ ] Job result is discards after 1 hour (TTL cleanup)

### Integration Test (manual)

- [ ] Connect to Snowflake trial account; import `TPCH_SF1.ORDERS`, `LINEITEM`, `CUSTOMER`, `NATION`
- [ ] Open right-click menu on `ORDERS` → "Generate Synthetic Data"
- [ ] Verify all related tables are pre-selected
- [ ] Set output_rows = 1,000 for each table, click Generate
- [ ] Verify progress view shows live status messages
- [ ] On completion, verify quality score is displayed (expect > 70 for TPCH)
- [ ] Download ZIP, open CSVs: verify `LINEITEM.O_ORDERKEY` values are all present in `ORDERS.O_ORDERKEY`
- [ ] Verify no row in the CSV is identical to a known TPCH sample value for free-text fields

---

## Data Flow Diagram

```
User selects datasets → clicks "Generate Synthetic Data"
        │
        ▼
POST /api/synthetic/generate
        │
        ├── Validate dataset_ids exist in DB
        ├── Resolve Dataset + Field + Relationship ORM objects
        ├── Create JobStore entry (status=pending)
        ├── Return 202 + job_id
        │
        └── [ThreadPoolExecutor background thread]
              │
              ├── SnowflakeProfiler.profile_tables()           ← NEW first step
              │       └── SELECT COUNT(*), COUNT(DISTINCT ...) → TableProfile[]
              │               (aggregate stats only — no rows transferred)
              │
              ├── SnowflakeSampler.sample_tables()
              │       └── SELECT * FROM ... TABLESAMPLE ... → pandas DataFrames
              │               (real data — in-memory only)
              │
              ├── SnowflakeSynthesizer._build_metadata(datasets, relationships, profiles)
              │       ├── cardinality_ratio → sdtype per column (full-table truth)
              │       ├── min/max → ScalarRange constraints
              │       ├── null_rate → null_frequency in metadata
              │       └── MultiTableMetadata + constraints list
              │
              ├── SnowflakeSynthesizer.train(samples)
              │       └── HMASynthesizer.fit(data)
              │               del samples   ← real data discarded here
              │
              ├── SnowflakeSynthesizer.generate(scale)
              │       └── synthesizer.sample(scale) → synthetic DataFrames
              │               + QualityReport → quality_score
              │
              ├── Serialize synthetic DataFrames → in-memory ZIP of CSVs
              │
              └── job_store.update(job_id, status=DONE, result=zip_bytes)

Frontend polls GET /api/synthetic/jobs/{job_id} every 3s
        │
        └── status=DONE → quality_score + download link visible
                │
                ▼
GET /api/synthetic/jobs/{job_id}/download
        └── stream ZIP bytes → browser download
                └── job_store discards result bytes (cleanup)
```

---

## Acceptance Criteria (Definition of Done)

- [ ] All backend unit tests pass (`uv run pytest tests/synthetic/`)
- [ ] SDV quality score ≥ 70 on TPCH_SF1 sample data (verified in manual integration test)
- [ ] ZIP download contains one CSV per selected table
- [ ] FK referential integrity holds: every FK value in child CSVs exists in parent CSV (verified by script)
- [ ] No real data values appear in any API response body
- [ ] Real sample DataFrames are not reachable after job completion (verified by `del` + GC in unit test)
- [ ] Frontend builds without TypeScript errors (`npm run build`)
- [ ] Progress polling does not create memory leaks (verified: old jobs are TTL-cleaned after 1 hour)
- [ ] "Generate Synthetic Data" option appears in the context menu only for datasets that were imported from Snowflake (not for manually created datasets, which have no source data to sample)

---

## Out of Scope for Phase 3

- Writing synthetic data back to Snowflake (a new schema or stage)
- Differential privacy / formal privacy guarantees (ε-DP)
- Per-column privacy configuration (e.g., "anonymize this column only")
- Streaming/incremental generation for very large tables (>1M rows)
- Persistent job queue (Celery + Redis); current implementation is in-process only
- Scheduler for automated nightly synthetic data refreshes
- BigQuery / Databricks source connectors for sampling (Snowflake only in Phase 3)
- UI to compare real vs. synthetic data distributions side by side (deferred to Phase 4)
- SDV `PARSynthesizer` for sequential/time-series data
