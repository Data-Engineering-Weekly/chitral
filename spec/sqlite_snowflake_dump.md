# SQLite Connector + Snowflake Extraction Plan

## Overview

Extract data from Snowflake via SQL commands run in the Snowflake UI, load the
CSVs into a local SQLite database, and build a generic SQLite connector (client,
profiler, sampler) that plugs into the existing synthesis pipeline with zero
changes to the Synthesizer.

## Architecture

```
Snowflake UI (SQL commands)
        │
        ▼ download CSVs
   CSV Files (one per table)
        │
        ▼ import_csv_to_sqlite.py
   SQLite DB (.db file)
        │
        ├── SQLiteConnector   (schema introspection)
        ├── SQLiteProfiler    (aggregate stats → TableProfile)
        └── SQLiteSampler     (row samples → TableSample)
                │
                ▼
        SnowflakeSynthesizer  (unchanged — only sees TableProfile + TableSample)
                │
                ▼
        Synthetic CSVs (ZIP download)
```

---

## Part 1: Snowflake Extraction SQL

Provide a documented set of SQL commands the user runs in the Snowflake web UI,
then downloads results as CSVs. Per table, 5 queries:

1. **Schema** -- column names, types, PK flags from
   `INFORMATION_SCHEMA.COLUMNS` + `TABLE_CONSTRAINTS`
2. **Row count** -- `SELECT COUNT(*)`
3. **Column stats** -- null count, distinct count, MIN/MAX/AVG/STDDEV for
   numerical, MIN/MAX for datetime, top-20 categories for low-cardinality
4. **JSON key paths** (only for VARIANT columns) -- `LATERAL FLATTEN` aggregate
5. **Row sample** -- `SELECT * ORDER BY RANDOM() LIMIT 10000`

Deliver as: `spec/snowflake_extraction_queries.md` (a runbook with
copy-pasteable SQL).

---

## Part 2: CSV-to-SQLite Import Script

A standalone script at `backend/scripts/import_csv_to_sqlite.py` that:

- Takes a directory of CSV files (one per table, named `{table_name}.csv`) and
  a target SQLite path.
- Optionally takes a schema CSV (exported from query 1 above) to preserve
  original Snowflake types as a `_synthlayer_column_types` metadata table in
  SQLite.
- Uses pandas `read_csv` + `to_sql` to load data into SQLite tables.
- Creates the metadata side table mapping
  `(table_name, column_name) → snowflake_type` so the SQLite
  profiler/synthesizer can use richer type info when available.

---

## Part 3: Generic SQLite Connector

New module at `backend/app/connectors/sqlite/` mirroring the Snowflake
connector structure.

### 3a. `client.py` -- SQLiteConnector + SQLiteConfig

- `SQLiteConfig`: `db_path: str` (path to the `.db` file), plus optional
  `database` and `schema` logical names (default `"main"`).
- `SQLiteConnector(BaseConnector)`: implements all 5 abstract methods:
  - `test_connection()` -- open the file, run `SELECT 1`
  - `list_databases()` -- return `["main"]` (or `PRAGMA database_list`)
  - `list_schemas()` -- return `["main"]`
  - `list_tables()` -- `SELECT name FROM sqlite_master WHERE type='table'`,
    enriched with row counts via `SELECT COUNT(*)`
  - `describe_table()` -- `PRAGMA table_info({table})` for columns; PK
    detection from the `pk` column in PRAGMA output. If the
    `_synthlayer_column_types` metadata table exists, use original Snowflake
    types instead of SQLite's limited type affinity.

### 3b. `profiler.py` -- SQLiteProfiler

Mirrors `SnowflakeProfiler` (returns `TableProfile` / `ColumnProfile` from
`app.connectors.snowflake.profiler`) but uses SQLite-compatible SQL:

- `COUNT(*)`, `COUNT(DISTINCT col)` -- identical
- `SUM(CASE WHEN col IS NULL THEN 1 ELSE 0 END)` instead of `COUNT_IF`
- `MIN/MAX/AVG` -- identical; `STDDEV` not built-in, compute manually via
  `SQRT(AVG(col*col) - AVG(col)*AVG(col))`
- Datetime MIN/MAX -- same
- Top categories -- same `GROUP BY ... ORDER BY freq DESC LIMIT 20`
- JSON discovery: use `json_each()` / `json_extract()` instead of
  `LATERAL FLATTEN` / `GET_PATH`. Only attempt if SQLite was compiled with
  JSON1 (check via `SELECT json('{}')`)
- If `_synthlayer_column_types` table exists, read original Snowflake types
  from there to drive type-aware profiling (numerical vs datetime vs
  categorical).

### 3c. `sampler.py` -- SQLiteSampler

Mirrors `SnowflakeSampler` (returns `TableSample`):

- `SELECT * FROM {table} ORDER BY RANDOM() LIMIT {max_rows}` -- SQLite supports
  `RANDOM()` natively.
- No `TABLESAMPLE` in SQLite, so always use ORDER BY RANDOM.
- JSON flattening: reuse existing `flatten_json_column()` from
  `app.connectors.snowflake.json_flattener` (it operates on DataFrames, not
  SQL -- fully reusable).

### 3d. `__init__.py`

Export `SQLiteConnector`, `SQLiteConfig`.

---

## Part 4: Schema + API Integration

### 4a. `schemas/connector.py`

Add `SQLiteCredentials(BaseModel)` with field `db_path: str` and optional
`database`/`schema_name` defaults.

### 4b. `schemas/synthetic.py`

Make `SynthesisRequest.credentials` accept either `SnowflakeCredentials` or
`SQLiteCredentials` using a discriminated union
(`Annotated[... | ..., Field(discriminator="connector_type")]`), adding a
`connector_type` literal field to each credentials schema.

### 4c. `api/connectors.py`

Add SQLite routes under `/api/connectors/sqlite/`:
- `POST /test` -- verify DB file exists and is readable
- `POST /introspect` -- list tables
- `POST /import` -- import table schemas into SynthLayer app DB (reuse
  `SnowflakeTransformer` logic since it only needs `TableInfo` + `FieldInfo`)

### 4d. `api/synthetic.py`

Update `_run_synthesis_pipeline` to branch on `connector_type`:
- If `"snowflake"` -- use existing `SnowflakeProfiler` + `SnowflakeSampler`
- If `"sqlite"` -- use new `SQLiteProfiler` + `SQLiteSampler`
- Everything downstream (Synthesizer, ZIP, job store) stays identical.

---

## Part 5: Tests

Add tests under `backend/tests/synthetic/`:
- `test_sqlite_profiler.py` -- create an in-memory SQLite DB, insert rows,
  verify `ColumnProfile` output
- `test_sqlite_sampler.py` -- verify `TableSample` DataFrame shapes and JSON
  flattening
- Update `conftest.py` if needed (no SDV stub changes required -- SQLite
  connector doesn't touch SDV)

---

## Key Files Changed/Created

**Created:**
- `spec/snowflake_extraction_queries.md`
- `backend/scripts/import_csv_to_sqlite.py`
- `backend/app/connectors/sqlite/__init__.py`
- `backend/app/connectors/sqlite/client.py`
- `backend/app/connectors/sqlite/profiler.py`
- `backend/app/connectors/sqlite/sampler.py`
- `backend/tests/synthetic/test_sqlite_profiler.py`
- `backend/tests/synthetic/test_sqlite_sampler.py`

**Modified:**
- `backend/app/schemas/connector.py` (add `SQLiteCredentials`)
- `backend/app/schemas/synthetic.py` (discriminated union for credentials)
- `backend/app/api/connectors.py` (add SQLite routes)
- `backend/app/api/synthetic.py` (branch on connector type)
