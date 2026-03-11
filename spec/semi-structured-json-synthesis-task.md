# Semi-Structured JSON Synthesis — Task Checklist

Tracks all implementation tasks required to ship the feature described in [`semi-structured-json-synthesis.md`](./semi-structured-json-synthesis.md).

**Depends on:** Phase 3 synthetic data pipeline must be complete ([`synthetic-data-task.md`](./synthetic-data-task.md)).

---

## 1. JSON Schema Discovery — `app/connectors/snowflake/json_flattener.py` (new file)

### 1.1 Data Structures

- [ ] Define `JsonFieldInfo` dataclass with fields: `key_path` (str), `value_type` (str: `"string"` | `"number"` | `"boolean"` | `"mixed"`), `presence_rate` (float), `distinct_count` (int), `top_values` (list[str]), `top_freqs` (list[float])
- [ ] Define `JsonColumnSchema` dataclass with fields: `column_name` (str), `total_json_rows` (int), `fields` (list[JsonFieldInfo]), `virtual_col_prefix` (str — derived as `"{column_name}__"`)

### 1.2 `discover_json_schema()`

- [ ] Accept parameters: Snowflake connection, `database`, `schema`, `table`, `json_col`, `total_rows`, and guardrail overrides (`max_depth=3`, `min_presence_rate=0.01`, `max_virtual_cols=50`, `max_key_paths=200`)
- [ ] Issue aggregate `LATERAL FLATTEN(recursive => true)` query against the full table:
  ```sql
  SELECT
      f.path::VARCHAR                    AS key_path,
      TYPEOF(f.value)                    AS value_type,
      COUNT(*)                           AS occurrence_count,
      COUNT(DISTINCT f.value::VARCHAR)   AS distinct_values
  FROM "{database}"."{schema}"."{table}",
       LATERAL FLATTEN(input => "{json_col}", recursive => true) f
  WHERE NOT IS_OBJECT(f.value) AND NOT IS_ARRAY(f.value)
  GROUP BY f.path, TYPEOF(f.value)
  ORDER BY occurrence_count DESC
  LIMIT {max_key_paths}
  ```
- [ ] Compute `presence_rate = occurrence_count / total_json_rows` for each key path (where `total_json_rows` = rows where JSON column is not null, obtained from the scalar profiler's null count)
- [ ] Filter out key paths where `presence_rate < min_presence_rate`
- [ ] Filter out key paths deeper than `max_depth` levels (count dots in `key_path`)
- [ ] Handle mixed types: if the same `key_path` appears with multiple `value_type` values, merge them into a single `JsonFieldInfo` with `value_type = "mixed"`, summing `occurrence_count` and taking the max `distinct_values`
- [ ] Sort remaining key paths by `presence_rate` descending, cap at `max_virtual_cols`
- [ ] For each qualifying key path with `distinct_values <= 500` (low cardinality), issue a top-20 values query:
  ```sql
  SELECT GET_PATH("{json_col}", '{key_path}')::VARCHAR AS val, COUNT(*) AS freq
  FROM "{database}"."{schema}"."{table}"
  WHERE GET_PATH("{json_col}", '{key_path}') IS NOT NULL
  GROUP BY val
  ORDER BY freq DESC
  LIMIT 20
  ```
- [ ] Populate `top_values` and `top_freqs` (normalized as fraction of non-null occurrences for that key)
- [ ] Skip top-values query for high-cardinality key paths (`distinct_values > 500`) — leave `top_values` and `top_freqs` empty
- [ ] Wrap all Snowflake errors in `ConnectorError`; never expose raw exceptions
- [ ] Return `JsonColumnSchema` with all qualifying `JsonFieldInfo` entries

### 1.3 `flatten_json_column()`

- [ ] Accept parameters: `df: pd.DataFrame`, `schema: JsonColumnSchema`
- [ ] Parse the JSON column values: handle both `str` (call `json.loads()`) and `dict` (already parsed by Snowflake connector) inputs; rows with `None` / `NaN` → empty dict
- [ ] Use `pd.json_normalize()` to flatten nested dicts into dot-separated columns
- [ ] Rename flattened columns: replace dots with `__` and prepend `schema.virtual_col_prefix` (e.g., `"utm.source"` → `"properties__utm__source"`)
- [ ] Keep only columns whose key path exists in `schema.fields`; drop any undiscovered paths
- [ ] Add missing virtual columns (key paths in schema but absent from all sample rows) as all-NaN columns
- [ ] Cast virtual columns to appropriate pandas dtypes:
  - `value_type = "number"` → `pd.to_numeric(errors="coerce")`
  - `value_type = "boolean"` → `bool` (nullable)
  - `value_type = "string"` or `"mixed"` → `str` (object dtype, NaN preserved)
- [ ] Drop the original JSON column from the DataFrame
- [ ] Return the modified DataFrame

### 1.4 `reconstruct_json_column()`

- [ ] Accept parameters: `df: pd.DataFrame`, `schema: JsonColumnSchema`
- [ ] For each row, collect all virtual columns matching `schema.virtual_col_prefix`
- [ ] Strip the prefix and split on `__` to rebuild nested dict structure (e.g., `"properties__utm__source"` → strip prefix → `"utm__source"` → split → `{"utm": {"source": value}}`)
- [ ] Omit keys where the virtual column value is `NaN` / `None` (key absent from this row)
- [ ] Cast numeric values back to `int` or `float` as appropriate (avoid JSON `"1440"` string for numeric fields)
- [ ] Serialize the dict to a JSON string (`json.dumps()`)
- [ ] Assign the JSON string to a new column with `schema.column_name`
- [ ] Drop all virtual columns from the DataFrame
- [ ] Return the modified DataFrame

---

## 2. Profiler Integration — `app/connectors/snowflake/profiler.py`

- [ ] Import `JsonColumnSchema` and `discover_json_schema` from `json_flattener`
- [ ] Add `json_schemas: dict[str, JsonColumnSchema] = field(default_factory=dict)` to `TableProfile` dataclass
- [ ] Define `_JSON_TYPES = {"JSON", "VARIANT", "OBJECT", "ARRAY"}` constant (or import from `transformer.py`)
- [ ] In `_profile_column()`, after the existing scalar profiling (null count, distinct count), add a check: if `lb_type` base is in `_JSON_TYPES`:
  - [ ] Check if `ColumnProfile.distinct_count <= 50` — if yes, skip JSON schema discovery (low-cardinality JSON is handled as categorical, no flattening needed)
  - [ ] Otherwise, call `discover_json_schema()` passing the Snowflake connection, table FQN, column name, and `total_rows - null_count` as `total_json_rows`
  - [ ] Store the returned `JsonColumnSchema` in `TableProfile.json_schemas[col_name]`
- [ ] Ensure the Snowflake connection is reused within `profile_table()` (do not open a new connection for JSON schema discovery — use the same `conn` already open for scalar profiling)
- [ ] Handle `discover_json_schema()` returning an empty schema (no qualifying key paths) gracefully — do not add to `json_schemas`, fall back to categorical treatment

---

## 3. Sampler Integration — `app/connectors/snowflake/sampler.py`

- [ ] Import `JsonColumnSchema` and `flatten_json_column` from `json_flattener`
- [ ] Add `json_schemas: dict[str, JsonColumnSchema] | None = None` parameter to `sample_table()`
- [ ] Add `json_schemas: dict[str, JsonColumnSchema] | None = None` parameter to `sample_tables()` (pass through to each `sample_table()` call)
- [ ] After fetching the sample DataFrame and before returning `TableSample`, if `json_schemas` is provided:
  - [ ] For each column name in `json_schemas` that exists in the DataFrame, call `flatten_json_column(df, schema)`
  - [ ] Update the DataFrame in place (or reassign)
- [ ] Add `json_schemas: dict[str, JsonColumnSchema] | None = None` field to `TableSample` dataclass so the synthesizer can access it during reconstruction
- [ ] Pass `json_schemas` through to the `TableSample` instance

---

## 4. Synthesizer Integration — `app/connectors/snowflake/synthesizer.py`

### 4.1 Metadata Registration (in `_build_metadata()`)

- [ ] Import `JsonColumnSchema`, `JsonFieldInfo`, and `reconstruct_json_column` from `json_flattener`
- [ ] Store JSON schemas on the synthesizer instance: `self._json_schemas: dict[str, dict[str, JsonColumnSchema]]` (keyed by `table_name` → `column_name` → schema), populated from `self._profiles`
- [ ] In the field iteration loop within `_build_metadata()`, when a field has `data_type` base in `{"JSON", "VARIANT", "OBJECT", "ARRAY"}`:
  - [ ] Check if a `JsonColumnSchema` exists for this field in the profile's `json_schemas`
  - [ ] If **no schema** (low-cardinality or discovery returned empty): keep existing behavior (`categorical` sdtype)
  - [ ] If **schema exists**: skip registering the original JSON column in SDV metadata, and instead register each virtual column:
    - [ ] For each `JsonFieldInfo` in the schema's `fields`:
      - [ ] Derive virtual column name: `schema.virtual_col_prefix + field.key_path.replace(".", "__")`
      - [ ] Determine sdtype using a new helper `_resolve_json_field_sdtype(field_info: JsonFieldInfo)`:
        - `value_type = "string"` and `distinct_count / total_json_rows <= 0.05` → `categorical`
        - `value_type = "string"` and ratio > 0.05 → `text`
        - `value_type = "number"` → `numerical`
        - `value_type = "boolean"` → `boolean`
        - `value_type = "mixed"` → `text`
      - [ ] Call `metadata.add_column(table_name, virtual_col_name, sdtype=sdtype)`
    - [ ] After adding all virtual columns for this JSON column, do NOT call `metadata.add_column()` for the original JSON column

### 4.2 Null Frequency Configuration

- [ ] For each virtual column registered, set null frequency from the profile:
  - `null_frequency = 1.0 - field_info.presence_rate`
  - [ ] Apply via `metadata.update_column(table_name, virtual_col_name, sdtype=sdtype)` with appropriate kwargs, or by configuring the column metadata directly (check SDV API for how to pass null frequency for each sdtype)

### 4.3 Post-Synthesis Reconstruction (in `generate()`)

- [ ] After `self._synthesizer.sample(scale=scale)` returns synthetic DataFrames:
  - [ ] For each table name in `self._json_schemas`:
    - [ ] For each JSON column schema in `self._json_schemas[table_name]`:
      - [ ] Call `reconstruct_json_column(synthetic_data[table_name], schema)` to reassemble virtual columns into JSON
      - [ ] Replace the table's DataFrame in `synthetic_data` with the reconstructed one
- [ ] Verify: the final output DataFrame has the original column names (e.g., `properties`), no virtual columns remain

---

## 5. Pipeline Orchestration — `app/api/synthetic.py`

- [ ] In the background synthesis task (inside the `ThreadPoolExecutor` submission), after `SnowflakeProfiler.profile_tables()` completes:
  - [ ] Extract `json_schemas` from each `TableProfile` and pass them to `SnowflakeSampler.sample_tables()` via the new `json_schemas` parameter
  - [ ] Specifically: build a `dict[str, dict[str, JsonColumnSchema]]` keyed by table name, and for each table's `sample_table()` call, pass the corresponding `json_schemas` dict
- [ ] No changes to the REST endpoint signatures or response schemas — JSON flattening/reconstruction is transparent to the API consumer

---

## 6. Unit Tests — `tests/synthetic/test_json_flattener.py` (new file)

### 6.1 Schema Discovery Tests

- [ ] `test_discover_basic_schema`: mock Snowflake to return 5 key paths with types and counts → verify `JsonColumnSchema` has 5 `JsonFieldInfo` entries with correct `key_path`, `value_type`, `presence_rate`, `distinct_count`
- [ ] `test_discover_respects_max_depth`: mock returns key paths at depths 1, 2, 3, 4 → verify depth-4 path is excluded when `max_depth=3`
- [ ] `test_discover_respects_min_presence`: mock returns a key with `presence_rate = 0.005` → verify it is excluded when `min_presence_rate = 0.01`
- [ ] `test_discover_respects_max_virtual_cols`: mock returns 60 key paths → verify only top 50 by presence rate are included
- [ ] `test_discover_mixed_types`: mock returns `"score"` key with both `INTEGER` and `VARCHAR` type rows → verify merged into single `JsonFieldInfo` with `value_type = "mixed"`
- [ ] `test_discover_top_values_low_cardinality`: mock returns key with `distinct_values = 20` → verify top-20 values query is issued and `top_values`/`top_freqs` populated
- [ ] `test_discover_top_values_high_cardinality`: mock returns key with `distinct_values = 1000` → verify top-values query is NOT issued, `top_values` is empty
- [ ] `test_discover_empty_result`: mock returns no rows from LATERAL FLATTEN → verify empty `JsonColumnSchema.fields` returned
- [ ] `test_discover_connector_error`: mock Snowflake raises exception → verify `ConnectorError` is raised

### 6.2 Flatten Tests

- [ ] `test_flatten_basic`: DataFrame with `properties` column containing `{"browser": "Chrome", "page": "/home"}` → verify `properties__browser` and `properties__page` columns created, original `properties` dropped
- [ ] `test_flatten_nested`: DataFrame with `{"utm": {"source": "google", "medium": "cpc"}}` → verify `properties__utm__source` and `properties__utm__medium` columns
- [ ] `test_flatten_missing_keys`: some rows have `{"browser": "Chrome"}`, others have `{"browser": "Firefox", "page": "/home"}` → verify `properties__page` is `NaN` for rows missing the key
- [ ] `test_flatten_null_json`: rows where JSON column is `None` → verify all virtual columns are `NaN` for those rows
- [ ] `test_flatten_numeric_casting`: key with `value_type = "number"` → verify virtual column dtype is numeric, not string
- [ ] `test_flatten_mixed_type_casting`: key with `value_type = "mixed"` → verify virtual column dtype is object (string), numeric values cast to string
- [ ] `test_flatten_undiscovered_keys_dropped`: DataFrame has key `"debug_id"` not in schema → verify no `properties__debug_id` column in output
- [ ] `test_flatten_missing_schema_keys_added`: schema has key `"experiment_id"` absent from all sample rows → verify `properties__experiment_id` column exists with all NaN

### 6.3 Reconstruct Tests

- [ ] `test_reconstruct_basic`: DataFrame with `properties__browser` and `properties__page` → verify `properties` column contains valid JSON with `{"browser": ..., "page": ...}`
- [ ] `test_reconstruct_nested`: `properties__utm__source` and `properties__utm__medium` → verify nested structure `{"utm": {"source": ..., "medium": ...}}`
- [ ] `test_reconstruct_nan_omitted`: `properties__page` is `NaN` for a row → verify that row's JSON does not contain the `"page"` key
- [ ] `test_reconstruct_numeric_types`: `properties__screen_width` = 1440 → verify JSON has `"screen_width": 1440` (number, not `"1440"` string)
- [ ] `test_reconstruct_virtual_cols_dropped`: after reconstruction, no `properties__*` columns remain in the DataFrame
- [ ] `test_reconstruct_all_nan_row`: all virtual columns are NaN for a row → verify `properties` is `"{}"` or `null` (empty object)

### 6.4 Round-Trip Tests

- [ ] `test_flatten_then_reconstruct_round_trip`: start with a DataFrame containing nested JSON, flatten, then reconstruct → verify the resulting JSON is structurally equivalent to the original (key-value pairs match, order may differ)
- [ ] `test_round_trip_preserves_non_json_columns`: other columns (`event_id`, `user_id`, `site_id`) are unchanged through flatten and reconstruct

### 6.5 Run Tests

- [ ] Run `uv run pytest tests/synthetic/test_json_flattener.py -v` and confirm all tests pass

---

## 7. Synthesizer Integration Tests — `tests/synthetic/test_synthesizer.py` (modify existing)

- [ ] `test_json_field_with_schema_registers_virtual_columns`: JSON field with a `JsonColumnSchema` in the profile → verify original column NOT in SDV metadata, virtual columns ARE registered with correct sdtypes
- [ ] `test_json_field_without_schema_falls_back_categorical`: JSON field with no `JsonColumnSchema` (e.g., low cardinality) → verify original column registered as `categorical` (existing behavior)
- [ ] `test_json_virtual_col_sdtype_string_low_cardinality`: `value_type = "string"`, low cardinality ratio → verify sdtype = `categorical`
- [ ] `test_json_virtual_col_sdtype_string_high_cardinality`: `value_type = "string"`, high cardinality ratio → verify sdtype = `text`
- [ ] `test_json_virtual_col_sdtype_number`: `value_type = "number"` → verify sdtype = `numerical`
- [ ] `test_json_virtual_col_sdtype_boolean`: `value_type = "boolean"` → verify sdtype = `boolean`
- [ ] `test_json_virtual_col_sdtype_mixed`: `value_type = "mixed"` → verify sdtype = `text`
- [ ] `test_json_virtual_col_null_frequency`: `presence_rate = 0.7` → verify null_frequency set to `0.3` on the virtual column
- [ ] `test_generate_reconstructs_json`: after `generate()`, output DataFrame has original JSON column name with valid JSON strings, no virtual columns remain
- [ ] `test_generate_all_null_json_column`: JSON column entirely NULL → column is NULL in synthetic output, no flattening attempted
- [ ] `test_generate_low_cardinality_json_no_flatten`: JSON column with `distinct_count <= 50` → treated as categorical, no virtual columns created
- [ ] Run `uv run pytest tests/synthetic/test_synthesizer.py -v` and confirm all tests pass (both existing and new tests)

---

## 8. Profiler Integration Tests — `tests/synthetic/test_profiler.py` (modify existing)

- [ ] `test_profile_json_column_triggers_discovery`: table with a JSON-typed column and `distinct_count > 50` → verify `discover_json_schema()` is called, `TableProfile.json_schemas` contains entry for that column
- [ ] `test_profile_json_column_low_cardinality_skips_discovery`: JSON column with `distinct_count <= 50` → verify `discover_json_schema()` is NOT called, `json_schemas` is empty
- [ ] `test_profile_json_column_empty_discovery`: `discover_json_schema()` returns empty schema → verify `json_schemas` does not contain entry for that column, column falls back to categorical
- [ ] `test_profile_reuses_connection_for_json_discovery`: verify the profiler does not open a separate Snowflake connection for JSON schema discovery (same `conn` object used)
- [ ] Run `uv run pytest tests/synthetic/test_profiler.py -v` and confirm all tests pass

---

## 9. Sampler Integration Tests — `tests/synthetic/test_sampler.py` (modify existing)

- [ ] `test_sample_with_json_schemas_flattens_columns`: pass `json_schemas` to `sample_table()` → verify returned DataFrame has virtual columns, original JSON column dropped
- [ ] `test_sample_without_json_schemas_unchanged`: `json_schemas=None` → verify DataFrame is unchanged (existing behavior)
- [ ] `test_sample_json_schemas_passed_through_on_table_sample`: verify `TableSample.json_schemas` is populated for downstream use by the synthesizer
- [ ] Run `uv run pytest tests/synthetic/test_sampler.py -v` and confirm all tests pass

---

## 10. End-to-End Integration Test

- [ ] Create an end-to-end test (can be manual or scripted) that exercises the full pipeline with a JSON column:
  1. Mock or use a Snowflake table with columns: `event_id` (PK), `user_id` (FK), `site_id` (VARCHAR), `properties` (VARIANT) containing nested JSON
  2. Run `SnowflakeProfiler.profile_table()` → verify `TableProfile.json_schemas["properties"]` is populated with expected key paths
  3. Run `SnowflakeSampler.sample_table()` with `json_schemas` → verify returned DataFrame has virtual columns (`properties__browser`, `properties__utm__source`, etc.)
  4. Run `SnowflakeSynthesizer` with the profile and sample → call `train()` then `generate()`
  5. Verify output DataFrame:
     - Has `properties` column with valid JSON strings
     - No `properties__*` virtual columns remain
     - JSON values are structurally valid (parseable, correct key names)
     - `event_id` and `user_id` columns are present and unchanged in type
     - JSON key presence rates in synthetic output are roughly proportional to the profile's `presence_rate` (within 2x tolerance)
  6. Verify privacy: no exact JSON blob from the training sample appears in the synthetic output (spot check)

---

## 11. Pipeline Orchestration Verification

- [ ] Run the full synthesis job via `POST /api/synthetic/generate` with a table containing a JSON column
- [ ] Verify the downloaded ZIP contains a CSV where the JSON column has valid, synthesized JSON values
- [ ] Verify the job status endpoint reports no errors or unexpected warnings related to JSON processing
- [ ] Verify job progress messages include JSON-related stages (if progress messages were added)

---

## 12. Acceptance Criteria Final Check

- [ ] All unit tests pass: `uv run pytest tests/synthetic/ -v`
- [ ] `json_flattener.py` has no linter errors: `uv run ruff check app/connectors/snowflake/json_flattener.py`
- [ ] Modified files have no linter errors: `uv run ruff check app/connectors/snowflake/profiler.py app/connectors/snowflake/sampler.py app/connectors/snowflake/synthesizer.py`
- [ ] JSON column with nested structure produces valid synthetic JSON in output CSV
- [ ] No virtual columns (`*__*`) leak into the final output DataFrame or CSV
- [ ] JSON key presence rates in synthetic output are within 2x of profiled rates (statistical fidelity)
- [ ] High-cardinality JSON sub-fields (URLs, free text) do not contain verbatim real values (privacy)
- [ ] Low-cardinality JSON columns (≤50 distinct blobs) still work with categorical treatment (regression check)
- [ ] Tables without JSON columns are unaffected (regression check)
- [ ] Existing unit tests in `test_synthesizer.py`, `test_profiler.py`, `test_sampler.py` still pass
