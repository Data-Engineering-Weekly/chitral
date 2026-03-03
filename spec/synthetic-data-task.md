# Synthetic Data — Task Checklist

Tracks all implementation tasks required to ship the feature described in [`synthetic-data.md`](./synthetic-data.md).

---

## 0. Project Setup

- [ ] Add `sdv>=1.12` and `pandas>=2.0` to `pyproject.toml` under the `connectors` optional dependency group
- [ ] Run `uv lock` to update `uv.lock`
- [ ] Verify `uv sync --extra connectors` installs SDV without conflicts
- [ ] Create `tests/synthetic/` directory with `__init__.py`

---

## 1. `SnowflakeProfiler` — `app/connectors/snowflake/profiler.py`

- [ ] Define `ColumnProfile` dataclass (all fields: `column_name`, `data_type`, `total_rows`, `null_count`, `null_rate`, `distinct_count`, `cardinality_ratio`, `min_value`, `max_value`, `mean_value`, `stddev_value`, `top_categories`, `top_category_freqs`, `min_datetime`, `max_datetime`)
- [ ] Define `TableProfile` dataclass (`table_name`, `schema_name`, `database`, `total_rows`, `columns`)
- [ ] Implement `SnowflakeProfiler.__init__(config: SnowflakeConfig)`
- [ ] Implement `profile_table()`:
  - [ ] Universal aggregates query: `COUNT(*)`, `COUNT_IF(col IS NULL)`, `COUNT(DISTINCT col)` per column
  - [ ] Compute `null_rate = null_count / total_rows` and `cardinality_ratio = distinct_count / total_rows`
  - [ ] Numerical columns (INTEGER, FLOAT, DECIMAL): run `MIN`, `MAX`, `AVG`, `STDDEV` query
  - [ ] Datetime columns (DATE, TIMESTAMP): run `MIN::VARCHAR`, `MAX::VARCHAR` query
  - [ ] Low-cardinality VARCHAR columns (`distinct_count ≤ 500`): run `GROUP BY … ORDER BY freq DESC LIMIT 20` to populate `top_categories` and `top_category_freqs`
  - [ ] Skip top-category query for high-cardinality columns (`distinct_count > 500`)
  - [ ] Handle empty table edge case: `total_rows = 0`, all numeric stats set to `None`
  - [ ] Wrap all Snowflake errors in `ConnectorError`; never expose raw exceptions
- [ ] Implement `profile_tables()` convenience method (calls `profile_table()` sequentially)
- [ ] Write unit tests in `tests/synthetic/test_profiler.py` (all cases from spec)
- [ ] Run `uv run pytest tests/synthetic/test_profiler.py -v` and confirm all tests pass

---

## 2. `SnowflakeSampler` — `app/connectors/snowflake/sampler.py`

- [ ] Define `TableSample` dataclass (`table_name`, `schema_name`, `database`, `data: pd.DataFrame`)
- [ ] Implement `SnowflakeSampler.__init__(config: SnowflakeConfig)`
- [ ] Implement `sample_table()`:
  - [ ] Estimate TABLESAMPLE percentage from `INFORMATION_SCHEMA.TABLES.ROW_COUNT`
  - [ ] Issue `SELECT * … TABLESAMPLE SYSTEM ({pct}) LIMIT {max_rows}`
  - [ ] Detect if TABLESAMPLE returns fewer rows than 80% of `max_rows`; fall back to `ORDER BY RANDOM() LIMIT {max_rows}`
  - [ ] Load result into `pandas.DataFrame`
  - [ ] Wrap all Snowflake errors in `ConnectorError`
- [ ] Implement `sample_tables()` convenience method
- [ ] Write unit tests in `tests/synthetic/test_sampler.py` (all cases from spec)
- [ ] Run `uv run pytest tests/synthetic/test_sampler.py -v` and confirm all tests pass

---

## 3. `SnowflakeSynthesizer` — `app/connectors/snowflake/synthesizer.py`

- [ ] Define `SynthesisResult` dataclass (`tables: dict[str, pd.DataFrame]`, `quality_score: float`, `diagnostic_warnings: list[str]`)
- [ ] Implement `SnowflakeSynthesizer.__init__(datasets, relationships, profiles)`
- [ ] Implement `_build_metadata()` → `(MultiTableMetadata, list[constraints])`:
  - [ ] Implement `_map_sdtype(field, column_profile)` — full cardinality-ratio-based mapping:
    - `INTEGER` / `BIGINT` / `FLOAT` / `DECIMAL` → `numerical`
    - `VARCHAR` with `cardinality_ratio ≤ 0.05` → `categorical`
    - `VARCHAR` with `cardinality_ratio > 0.05` → `text`
    - `VARCHAR` with no profile → fall back to sample-based heuristic (≤50 distinct)
    - `BOOLEAN` → `boolean`
    - `DATE` → `datetime` (format `%Y-%m-%d`)
    - `TIMESTAMP` / `DATETIME` → `datetime` (format `%Y-%m-%d %H:%M:%S`)
    - `JSON` / `BINARY` → `categorical`
  - [ ] Call `metadata.set_primary_key()` for PK fields
  - [ ] Call `metadata.add_relationship()` for each `Relationship` ORM (parse column from `source_handle` / `target_handle`)
  - [ ] Implement `_parse_handle_column(handle: str) -> str` (e.g., `"col-user_id-source"` → `"user_id"`)
  - [ ] Apply `null_frequency` from `ColumnProfile.null_rate` via `metadata.update_column()`
  - [ ] Add `ScalarRange` constraints for numerical columns (using `min_value`, `max_value` from profile)
  - [ ] Add datetime range constraints from `min_datetime` / `max_datetime`
  - [ ] Implement topological sort (Kahn's algorithm) over the relationship graph
  - [ ] Detect cycles; fall back to per-table single-table mode on cycle, emit warning
- [ ] Implement `train(samples: list[TableSample])`:
  - [ ] Instantiate `HMASynthesizer(self._metadata)` with constraints
  - [ ] Call `synthesizer.fit({table_name: df, …})`
  - [ ] `del samples` immediately after fit completes (memory cleanup)
- [ ] Implement `generate(scale: float) -> SynthesisResult`:
  - [ ] Call `synthesizer.sample(scale=scale)`
  - [ ] Run `sdv.evaluation.multi_table.evaluate_quality()` → quality score
  - [ ] Collect per-column diagnostic warnings
  - [ ] Post-synthesis sanity check: verify numerical column stddev within 20% of `profile.stddev_value`; add warning if not
  - [ ] Return `SynthesisResult`
- [ ] Write unit tests in `tests/synthetic/test_synthesizer.py` (all cases from spec)
- [ ] Run `uv run pytest tests/synthetic/test_synthesizer.py -v` and confirm all tests pass

---

## 4. `JobStore` — `app/core/jobs.py`

- [ ] Define `JobStatus` enum (`PENDING`, `RUNNING`, `DONE`, `FAILED`)
- [ ] Define `Job` dataclass (`id`, `status`, `created_at`, `updated_at`, `progress_message`, `result`, `error`)
- [ ] Implement `JobStore` with thread-safe `_jobs` dict (use `threading.Lock`)
- [ ] Implement `JobStore.create() -> Job`
- [ ] Implement `JobStore.get(job_id) -> Job | None`
- [ ] Implement `JobStore.update(job_id, **kwargs) -> None`
- [ ] Implement TTL cleanup: background thread sweeps jobs older than 1 hour and discards `Job.result` bytes
- [ ] Write unit tests in `tests/synthetic/test_jobs.py`
- [ ] Run `uv run pytest tests/synthetic/test_jobs.py -v` and confirm all tests pass

---

## 5. Pydantic Schemas — `app/schemas/synthetic.py`

- [ ] Define `TableSynthesisConfig` (`dataset_id`, `table_name`, `sample_rows`, `output_rows`)
- [ ] Define `SynthesisRequest` (`credentials`, `database`, `schema_name`, `tables`, `preserve_relationships`, `scale`)
- [ ] Define `SynthesisJobResponse` (`job_id`, `status`, `message`)
- [ ] Define `SynthesisStatusResponse` (`job_id`, `status`, `progress_message`, `quality_score`, `diagnostic_warnings`, `download_url`, `error`)
- [ ] Re-export all schemas from `app/schemas/__init__.py`

---

## 6. REST Endpoints — `app/api/synthetic.py`

- [ ] Create FastAPI router with prefix `/api/synthetic`, tag `synthetic`
- [ ] Implement `POST /api/synthetic/generate`:
  - [ ] Validate all `dataset_id` values exist in DB; return HTTP 422 if any missing
  - [ ] Resolve `Dataset`, `Field`, and `Relationship` ORM objects for selected tables
  - [ ] Check for relationships when `preserve_relationships=true`; downgrade to single-table with warning if none
  - [ ] Create `Job` in `job_store`; return HTTP 202 with `job_id`
  - [ ] Submit background task to `ThreadPoolExecutor`:
    - Update job progress messages at each stage
    - `SnowflakeProfiler.profile_tables()`
    - `SnowflakeSampler.sample_tables()`
    - `SnowflakeSynthesizer(...).train(samples)`
    - `synthesizer.generate(scale)`
    - Serialize to in-memory ZIP of CSVs (one file per table)
    - Store ZIP bytes in `job.result`; set `job.status = DONE`
  - [ ] On any exception: set `job.status = FAILED`, `job.error = sanitized_message`
- [ ] Implement `GET /api/synthetic/jobs/{job_id}`:
  - [ ] Return 404 if job not found
  - [ ] Return `SynthesisStatusResponse` with correct fields per status
- [ ] Implement `GET /api/synthetic/jobs/{job_id}/download`:
  - [ ] Return HTTP 409 if job not `DONE`
  - [ ] Stream ZIP bytes as `application/zip`
  - [ ] Set `Content-Disposition: attachment; filename="synthetic_data_{job_id}.zip"`
  - [ ] Discard `job.result` after streaming (free memory)
- [ ] Write unit tests in `tests/synthetic/test_synthetic_api.py` (all cases from spec)
- [ ] Run `uv run pytest tests/synthetic/test_synthetic_api.py -v` and confirm all tests pass

---

## 7. Register Router — `app/main.py`

- [ ] Import `synthetic` router from `app.api.synthetic`
- [ ] Register with `app.include_router(synthetic.router, prefix=settings.api_prefix, tags=["synthetic"])`

---

## 8. Frontend Components

- [ ] Create `frontend/src/components/synthetic/` directory

### `SyntheticDataPanel.tsx`
- [ ] Build slide-in panel (mirroring `ConnectorsSidebar` pattern)
- [ ] Add "Generate Synthetic Data" option to right-click context menu on `DatasetNode` (Snowflake-imported datasets only)
- [ ] Pre-select the right-clicked dataset + all related datasets (via relationship graph)
- [ ] Render `TableConfigList` for each selected table

### `TableConfigList.tsx`
- [ ] Render one row per selected dataset with editable `output_rows` field
- [ ] Allow deselection of individual tables
- [ ] Show "Preserve relationships" checkbox (default on; disabled with tooltip if no relationships exist)
- [ ] "Generate" button → calls `useSyntheticData.startGeneration()`

### `SynthesisProgressView.tsx`
- [ ] Show indeterminate progress bar while job is `running`
- [ ] Poll `GET /api/synthetic/jobs/{job_id}` every 3 seconds via `useSyntheticData.pollJobStatus()`
- [ ] Display live `progress_message` from job status
- [ ] On `done`: render `QualityScoreBadge` + "Download ZIP" button
- [ ] On `failed`: render red error message

### `QualityScoreBadge.tsx`
- [ ] Colored ring: green (≥ 80), yellow (60–79), red (< 60)
- [ ] Expandable section with per-column diagnostic warnings
- [ ] Tooltip explaining the quality score
- [ ] Visually verify panel, progress view, and quality badge render correctly in the browser

### `useSyntheticData.ts`
- [ ] Implement `startGeneration(request) -> Promise<job_id>`
- [ ] Implement `pollJobStatus(jobId) -> Promise<SynthesisStatusResponse>`
- [ ] Implement `downloadResults(jobId)` (triggers browser file download)
- [ ] Expose `isGenerating`, `currentJob`, `error` state
- [ ] Run `npm run build` inside `frontend/` and confirm no TypeScript errors

---

## 9. Integration & Manual Testing

- [ ] Connect to Snowflake trial (`SNOWFLAKE_SAMPLE_DATA.TPCH_SF1`)
- [ ] Import `ORDERS`, `LINEITEM`, `CUSTOMER`, `NATION`
- [ ] Trigger "Generate Synthetic Data" from canvas context menu
- [ ] Verify related tables are pre-selected
- [ ] Set `output_rows = 1,000`, click Generate
- [ ] Verify progress messages appear for each pipeline stage
- [ ] Verify quality score ≥ 70 on completion
- [ ] Download ZIP; confirm one CSV per table
- [ ] Confirm every `LINEITEM.O_ORDERKEY` value exists in `ORDERS.O_ORDERKEY` (FK integrity check)
- [ ] Confirm no row in text columns matches a known TPCH real value

---

## 10. Acceptance Criteria Final Check

- [ ] All unit tests pass: `uv run pytest tests/synthetic/ -v`
- [ ] SDV quality score ≥ 70 on TPCH integration test
- [ ] ZIP contains one CSV per selected table
- [ ] FK referential integrity holds across all CSVs
- [ ] No real data values appear in any API JSON response
- [ ] Sample DataFrames are not reachable in memory after job completion
- [ ] Frontend builds without TypeScript errors: `npm run build`
- [ ] Job TTL cleanup verified (jobs older than 1 hour have `result` discarded)
- [ ] "Generate Synthetic Data" menu item hidden for manually-created (non-Snowflake) datasets
