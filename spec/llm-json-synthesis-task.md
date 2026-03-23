# LLM JSON Synthesis — Task Checklist

Tracks all implementation tasks required to ship the feature described in [`llm-json-synthesis.md`](./llm-json-synthesis.md).

**Depends on:** Phase 3.1 semi-structured JSON synthesis must be complete ([`semi-structured-json-synthesis-task.md`](./semi-structured-json-synthesis-task.md)).

---

## 0. Project Setup

- [ ] Add `openai>=1.30` to `pyproject.toml` under `[project.optional-dependencies.connectors]` alongside existing `sdv>=1.12` and `pandas>=2.0`
- [ ] Run `uv lock` to update `uv.lock`
- [ ] Run `uv sync --extra connectors` and verify `openai` installs without conflicts
- [ ] Verify `import openai` succeeds inside the virtualenv: `cd backend && source .venv/bin/activate && uv run python -c "import openai; print(openai.__version__)"`

---

## 1. Configuration — `app/core/config.py`

- [ ] Add `openai_api_key: str | None = None` to `Settings` class
- [ ] Add `openai_model: str = "gpt-4o-mini"` to `Settings` class
- [ ] Add `openai_max_concurrent: int = 5` to `Settings` class
- [ ] Add `llm_batch_size: int = 50` to `Settings` class
- [ ] Add `llm_include_few_shot: bool = True` to `Settings` class
- [ ] Verify settings are picked up from environment variables (pydantic-settings reads `OPENAI_API_KEY`, `OPENAI_MODEL`, etc. automatically via `SettingsConfigDict(env_file=".env")`)
- [ ] Add `OPENAI_API_KEY=` to `.env.example` if one exists, or add a comment in `config.py` noting the env var name

---

## 2. LLM JSON Generator — `app/connectors/snowflake/llm_json.py` (new file)

### 2.1 Data Structures

- [ ] Define `GenerationStats` dataclass with fields: `total_prompt_tokens` (int), `total_completion_tokens` (int), `total_api_calls` (int), `failed_batches` (int), `model` (str)

### 2.2 `LLMJsonGenerator` Class

- [ ] Define `LLMJsonGenerator.__init__(api_key: str, model: str = "gpt-4o-mini", max_concurrent: int = 5, batch_size: int = 50)`
- [ ] Store `api_key`, `model`, `max_concurrent`, `batch_size` as instance attributes
- [ ] Instantiate `openai.OpenAI(api_key=api_key)` client in `__init__`
- [ ] Store a `GenerationStats` instance as `self._stats` for cumulative tracking

### 2.3 `generate_json_column()`

- [ ] Accept parameters: `schema: JsonColumnSchema`, `num_rows: int`, `context_df: pd.DataFrame | None = None`, `few_shot_samples: list[dict] | None = None`
- [ ] Return `tuple[pd.Series, GenerationStats]` — the Series contains JSON strings (one per row), Stats contains token usage
- [ ] Split `num_rows` into batches of `self.batch_size` — compute `batch_ranges: list[tuple[int, int]]` as `[(0, 50), (50, 100), ...]`
- [ ] For each batch, call `_generate_single_batch()` with the corresponding slice of `context_df`
- [ ] Use `concurrent.futures.ThreadPoolExecutor(max_workers=self.max_concurrent)` to parallelize batch API calls
- [ ] Concatenate all batch results into a single `pd.Series` of length `num_rows`
- [ ] Return the Series and cumulative `GenerationStats`

### 2.4 `_generate_single_batch()`

- [ ] Accept parameters: `schema: JsonColumnSchema`, `batch_size: int`, `context_rows: pd.DataFrame | None`, `few_shot_samples: list[dict] | None`
- [ ] Return `list[dict]` — one parsed JSON dict per row in this batch
- [ ] Build system message via `_build_system_message()`
- [ ] Build user message via `_build_user_message(schema, batch_size, context_rows, few_shot_samples)`
- [ ] Call `self._client.chat.completions.create()` with:
  - `model=self.model`
  - `messages=[{"role": "system", "content": system_msg}, {"role": "user", "content": user_msg}]`
  - `response_format={"type": "json_object"}`
  - `temperature=0.8` (enough variation to avoid repetitive output)
- [ ] Parse response content as JSON: `json.loads(response.choices[0].message.content)`
- [ ] Extract the `"rows"` key from the parsed response (the array of generated objects)
- [ ] Validate each object via `_validate_object(obj, schema)`
- [ ] If parse fails or `"rows"` key missing: retry up to 2 times with exponential backoff (`1s`, `3s`)
- [ ] If validation fails for individual objects: collect invalid indices, generate replacements in a follow-up mini-batch
- [ ] Update `self._stats` with `response.usage.prompt_tokens` and `response.usage.completion_tokens`
- [ ] On final failure after retries: fill failed rows with `None` (null JSON), increment `self._stats.failed_batches`
- [ ] Serialize each valid dict to a JSON string via `json.dumps(obj)`
- [ ] Return list of JSON strings (or `None` for failed rows)

### 2.5 `_build_system_message()`

- [ ] Return a static string:
  ```
  You are a synthetic data generator. You produce realistic JSON objects that match a given schema.
  Each object must be internally consistent — related fields should have values that make sense together.
  Return ONLY a JSON object with a key "rows" containing an array of generated objects.
  Do not include any explanation, markdown, or text outside the JSON.
  ```

### 2.6 `_build_user_message()`

- [ ] Accept parameters: `schema: JsonColumnSchema`, `batch_size: int`, `context_rows: pd.DataFrame | None`, `few_shot_samples: list[dict] | None`
- [ ] Build a "Fields" section from `schema.fields`: for each `JsonFieldInfo`:
  - Format: `- {key_path} ({value_type}, {presence_rate*100:.0f}% present)`
  - If `top_values` is non-empty: append `: {formatted_distribution}` showing top values with percentages
  - If `value_type == "number"` and `top_values` has numeric entries: describe as `range approximately {min}-{max}`
  - If `value_type == "boolean"`: describe as `true/false`
- [ ] Build a "Examples" section from `few_shot_samples` (if provided and non-empty):
  - Include up to 3 examples as formatted JSON strings (one per line)
  - If `few_shot_samples` is `None` or empty: omit this section entirely
- [ ] Build a "Context" section from `context_rows` (if provided and non-empty):
  - Select up to 5 context columns via `_select_context_columns(context_rows)`
  - Format as `Row {i}: col1=val1, col2=val2, ...` for each row in the batch
  - If no suitable context columns: omit this section entirely
- [ ] Build a "Rules" section with fixed instructions:
  - Respect frequency distributions for categorical fields
  - Randomly omit fields with `presence < 100%` at approximately the stated rate
  - Related fields must be semantically consistent
  - Do not copy examples verbatim
- [ ] Assemble all sections into the final user message string
- [ ] Prepend with: `Generate {batch_size} JSON objects matching this schema:`

### 2.7 `_validate_object()`

- [ ] Accept parameters: `obj: Any`, `schema: JsonColumnSchema`
- [ ] Return `bool` — `True` if the object passes validation
- [ ] Check `isinstance(obj, dict)` — reject lists, strings, nulls
- [ ] For each `JsonFieldInfo` in `schema.fields` with `presence_rate >= 0.95`:
  - Check that the corresponding key exists in `obj` (using dot-path traversal for nested keys)
  - Do NOT reject if missing — just flag for warning. Missing required fields reduce quality but don't invalidate
- [ ] For each key present in `obj` that matches a schema field:
  - If `value_type == "number"`: check `isinstance(value, (int, float))`
  - If `value_type == "boolean"`: check `isinstance(value, bool)`
  - If check fails: coerce if possible (`str(value)` for string, `float(value)` for number), reject if not coercible
- [ ] Return `True` if no fatal errors (object is a dict with at least some valid fields)

### 2.8 `_select_context_columns()`

- [ ] Accept parameters: `df: pd.DataFrame`
- [ ] Return `list[str]` — up to 5 column names suitable for context injection
- [ ] Exclude columns that look like IDs: column name contains `_id` or `id_` or equals `id`, or column has dtype that looks like UUID
- [ ] Exclude columns with cardinality ratio > 0.5 (high cardinality text — adds noise)
- [ ] Exclude columns with all null values
- [ ] Sort remaining by cardinality ascending (lowest cardinality = most useful context)
- [ ] Return top 5

---

## 3. JSON Sample Preservation — Samplers

### 3.1 Snowflake Sampler — `app/connectors/snowflake/sampler.py`

- [ ] Add `json_samples: dict[str, list[dict]] = field(default_factory=dict)` to `TableSample` dataclass
- [ ] In `sample_tables()`, in the loop where `flatten_json_column()` is called for each JSON column:
  - **Before** calling `flatten_json_column()`, extract up to 5 non-null raw JSON values from the DataFrame column
  - Parse each value: if `str`, call `json.loads()`; if already `dict`, use as-is; skip values that are not dicts
  - Store in a local `json_samples: dict[str, list[dict]]`
  - After all JSON columns are processed, assign `json_samples` to `TableSample.json_samples`
- [ ] The `flatten_json_column()` call remains unchanged — it still runs and flattens for SDV (needed when LLM is not available or for low-cardinality JSON)

### 3.2 SQLite Sampler — `app/connectors/sqlite/sampler.py`

- [ ] Apply identical changes as the Snowflake sampler:
  - Add `json_samples` field to `TableSample` if SQLite uses its own dataclass (check if it shares `TableSample` from Snowflake sampler)
  - Before flattening, extract raw JSON samples
  - Store on `TableSample.json_samples`

---

## 4. Synthesizer Integration — `app/connectors/snowflake/synthesizer.py`

### 4.1 Constructor Changes

- [ ] Add `llm_generator: "LLMJsonGenerator | None" = None` parameter to `SDVSynthesizer.__init__()`
- [ ] Store as `self._llm_generator = llm_generator`
- [ ] Add `self._json_few_shot: dict[str, dict[str, list[dict]]] = {}` for per-table, per-column few-shot samples

### 4.2 `_build_metadata()` Changes

- [ ] In the field iteration loop, at the existing JSON branch (`if base_type in _JSON_LB_TYPES and f.name in table_json_schemas`):
  - If `self._llm_generator is not None`: execute `continue` immediately (skip virtual column registration entirely)
  - If `self._llm_generator is None`: keep existing virtual column registration logic unchanged
- [ ] After the field iteration loop (after all tables processed), add API key validation:
  - Check if any table has non-empty `self._json_schemas` entries
  - If yes and `self._llm_generator is None`: raise `ConnectorError("Synthesis requires an OpenAI API key for JSON/VARIANT column generation. Set the OPENAI_API_KEY environment variable.")`

### 4.3 `train()` Changes

- [ ] Before the existing `del` of sample DataFrames, if `self._llm_generator is not None`:
  - For each `TableSample` in `samples`:
    - If `sample.json_samples` is non-empty, store it: `self._json_few_shot[sample.table_name] = sample.json_samples`

### 4.4 `generate()` Changes

- [ ] After `self._enforce_constraint_pairs(synthetic_data)`, add conditional branching:
  - If `self._llm_generator is not None`: call `self._generate_json_via_llm(synthetic_data)` (new method)
  - Else: call existing `self._reconstruct_json_columns(synthetic_data)`
- [ ] Implement `_generate_json_via_llm(self, synthetic_data: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]`:
  - For each `table_name` in `self._json_schemas`:
    - Skip if `table_name not in synthetic_data`
    - Get `df = synthetic_data[table_name]`
    - Get `few_shot = self._json_few_shot.get(table_name, {})`
    - For each `col_name, js` in `self._json_schemas[table_name].items()`:
      - Call `self._llm_generator.generate_json_column(schema=js, num_rows=len(df), context_df=df, few_shot_samples=few_shot.get(col_name))`
      - Unpack `(json_series, stats)` from the result
      - Assign `df[js.column_name] = json_series`
      - Store `stats` for diagnostic warnings
    - Also drop any leftover virtual columns (columns starting with `js.virtual_col_prefix`) from the DataFrame — these may exist if the sampler still flattened for SDV
    - Assign `synthetic_data[table_name] = df`
  - Return `synthetic_data`
- [ ] After LLM generation, add token usage to `warnings_list`:
  - Format: `"LLM JSON generation: {total_api_calls} API calls, {prompt_tokens + completion_tokens} tokens ({model})"`
  - If `failed_batches > 0`: add `"LLM: {failed_batches} batch(es) failed; some JSON values may be null"`

---

## 5. Pipeline Orchestration — `app/api/synthetic.py`

- [ ] Import `LLMJsonGenerator` from `app.connectors.snowflake.llm_json` (guarded: only import if `settings.openai_api_key` is set)
- [ ] Import `settings` from `app.core.config`
- [ ] In `_run_synthesis_pipeline()`, after profiling and before synthesizer instantiation:
  - Check if `settings.openai_api_key` is truthy
  - If yes: instantiate `LLMJsonGenerator(api_key=settings.openai_api_key, model=settings.openai_model, max_concurrent=settings.openai_max_concurrent, batch_size=settings.llm_batch_size)`
  - If no: set `llm_generator = None`
- [ ] Pass `llm_generator=llm_generator` to `SDVSynthesizer(...)` constructor
- [ ] Add progress message after SDV generation and before LLM generation (if LLM generator is present and profiles have JSON schemas):
  - `update("Generating JSON columns via LLM…")`
- [ ] No changes to REST endpoint signatures — the LLM integration is transparent

---

## 6. Unit Tests — `tests/synthetic/test_llm_json.py` (new file)

### 6.1 Prompt Building Tests

- [ ] `test_build_user_message_basic_schema`: create a `JsonColumnSchema` with 3 fields (string categorical, number, boolean) → verify user message contains field descriptions with types and presence rates
- [ ] `test_build_user_message_with_top_values`: field with `top_values=["Chrome", "Safari"]` and `top_freqs=[0.6, 0.4]` → verify message contains `"Chrome" (60%), "Safari" (40%)`
- [ ] `test_build_user_message_with_few_shot`: pass 2 few-shot samples → verify "Examples" section appears with formatted JSON
- [ ] `test_build_user_message_without_few_shot`: pass `few_shot_samples=None` → verify "Examples" section is omitted
- [ ] `test_build_user_message_with_context`: pass a context DataFrame with `country` and `plan` columns → verify "Context" section appears with `Row 0: country=US, plan=enterprise` format
- [ ] `test_build_user_message_without_context`: pass `context_df=None` → verify "Context" section is omitted
- [ ] `test_build_user_message_nested_keys`: field with `key_path="utm.source"` → verify message shows `utm.source` (dot notation, not `__`)

### 6.2 Context Column Selection Tests

- [ ] `test_select_context_excludes_id_columns`: DataFrame with `user_id`, `country`, `plan` columns → verify `user_id` is excluded
- [ ] `test_select_context_excludes_high_cardinality`: DataFrame where `email` has cardinality ratio > 0.5 → verify `email` is excluded
- [ ] `test_select_context_max_5_columns`: DataFrame with 10 suitable columns → verify only 5 returned
- [ ] `test_select_context_empty_df`: empty DataFrame → verify empty list returned
- [ ] `test_select_context_all_id_columns`: all columns are ID-like → verify empty list returned

### 6.3 Validation Tests

- [ ] `test_validate_valid_object`: dict with all required fields → returns `True`
- [ ] `test_validate_non_dict`: pass a list → returns `False`
- [ ] `test_validate_null`: pass `None` → returns `False`
- [ ] `test_validate_missing_optional_field`: dict missing a field with `presence_rate=0.5` → returns `True`
- [ ] `test_validate_wrong_number_type`: number field has string value `"not_a_number"` → appropriate handling (coerce or flag)
- [ ] `test_validate_boolean_field`: boolean field with `True`/`False` → returns `True`

### 6.4 Batch Generation Tests (mocked OpenAI)

- [ ] `test_generate_single_batch`: mock OpenAI to return valid `{"rows": [...]}` → verify returned list of dicts matches batch size
- [ ] `test_generate_multiple_batches`: 120 rows with batch_size=50 → verify 3 API calls made, all rows populated
- [ ] `test_generate_retry_on_malformed_response`: mock first call to return invalid JSON, second call returns valid → verify retry works, `failed_batches` stat is 0
- [ ] `test_generate_retry_exhausted`: mock all retries to return invalid JSON → verify affected rows are `None`, `failed_batches` stat > 0
- [ ] `test_generate_tracks_token_usage`: mock response with `usage.prompt_tokens=100, usage.completion_tokens=200` → verify `GenerationStats` totals are correct across batches
- [ ] `test_generate_column_returns_series`: verify `generate_json_column()` returns a `pd.Series` of length `num_rows` with JSON strings
- [ ] `test_generate_column_null_for_failed_rows`: mock partial failure → verify failed rows contain `None` in the Series

### 6.5 Integration Test with Schema

- [ ] `test_generate_from_real_schema`: create a `JsonColumnSchema` matching the `properties` example from the spec (browser, os, utm.source, utm.medium, screen_width, page_title) → mock OpenAI to return realistic objects → verify output Series contains parseable JSON with expected keys

### 6.6 Run Tests

- [ ] Run `cd backend && source .venv/bin/activate && uv run pytest tests/synthetic/test_llm_json.py -v` and confirm all tests pass

---

## 7. Synthesizer Integration Tests — `tests/synthetic/test_synthesizer_llm.py` (new file)

- [ ] `test_llm_generator_skips_virtual_columns_in_metadata`: instantiate `SDVSynthesizer` with a mock `LLMJsonGenerator` + dataset with JSON field having a `JsonColumnSchema` → verify no virtual columns registered in SDV metadata, original JSON column also not registered
- [ ] `test_no_llm_raises_when_json_schemas_exist`: instantiate `SDVSynthesizer` without `llm_generator` but with a dataset containing JSON columns with discovered schemas → verify `ConnectorError` is raised with message containing "OPENAI_API_KEY"
- [ ] `test_no_llm_no_error_without_json_schemas`: instantiate `SDVSynthesizer` without `llm_generator` and dataset with no JSON columns → verify no error raised
- [ ] `test_low_cardinality_json_no_llm_no_error`: instantiate without `llm_generator`, JSON column has no `JsonColumnSchema` (low cardinality, categorical treatment) → verify no error raised
- [ ] `test_train_preserves_few_shot_samples`: call `train()` with `TableSample` containing `json_samples` → verify `self._json_few_shot` is populated
- [ ] `test_generate_calls_llm_generator`: mock `llm_generator.generate_json_column()` to return a Series of JSON strings → call `generate()` → verify mock was called with correct `schema`, `num_rows`, `context_df`, `few_shot_samples`
- [ ] `test_generate_merges_llm_json_with_flat_data`: mock LLM returns JSON Series → verify output DataFrame has both flat columns (from SDV) and JSON column (from LLM), no virtual columns remain
- [ ] `test_generate_diagnostic_warnings_include_token_usage`: mock LLM returns `GenerationStats` with token counts → verify `SynthesisResult.diagnostic_warnings` contains token usage string
- [ ] Run `cd backend && source .venv/bin/activate && uv run pytest tests/synthetic/test_synthesizer_llm.py -v` and confirm all tests pass

---

## 8. Existing Tests — Regression Check

- [ ] Run `cd backend && source .venv/bin/activate && uv run pytest tests/synthetic/ -v` and confirm ALL existing tests still pass
- [ ] Specifically verify:
  - `test_synthesizer.py` — existing JSON virtual column tests still work (they exercise the non-LLM path)
  - `test_json_flattener.py` — flatten/reconstruct tests unchanged
  - `test_profiler.py` — profiling tests unchanged

---

## 9. Pipeline Orchestration Verification

- [ ] Set `OPENAI_API_KEY` environment variable to a valid key
- [ ] Run the backend: `cd backend && source .venv/bin/activate && uv run run.py`
- [ ] Trigger a synthesis job via `POST /api/synthetic/generate` with a table containing a JSON/VARIANT column
- [ ] Verify job progress messages include "Generating JSON columns via LLM…"
- [ ] Verify job completes successfully with status `done`
- [ ] Download the ZIP and verify the CSV contains a JSON column with valid, semantically coherent JSON values
- [ ] Verify `diagnostic_warnings` includes token usage information
- [ ] Test error case: unset `OPENAI_API_KEY`, trigger synthesis with JSON table → verify job fails with clear error message about missing API key

---

## 10. Acceptance Criteria Final Check

- [ ] All unit tests pass: `cd backend && source .venv/bin/activate && uv run pytest tests/synthetic/ -v`
- [ ] New files have no linter errors: `uv run ruff check app/connectors/snowflake/llm_json.py`
- [ ] Modified files have no linter errors: `uv run ruff check app/connectors/snowflake/synthesizer.py app/connectors/snowflake/sampler.py app/core/config.py app/api/synthetic.py`
- [ ] JSON columns in synthetic output contain semantically coherent values (browser matches OS, city matches country, etc.)
- [ ] No virtual columns (`*__*`) leak into the final output DataFrame or CSV
- [ ] Token usage is reported in `diagnostic_warnings`
- [ ] Missing `OPENAI_API_KEY` raises a clear `ConnectorError` (not a silent fallback)
- [ ] Low-cardinality JSON columns (<=50 distinct values) still work with categorical treatment (no LLM needed)
- [ ] Tables without JSON columns are unaffected (regression check)
- [ ] Few-shot examples can be disabled via `LLM_INCLUDE_FEW_SHOT=false`
- [ ] Existing tests in `test_synthesizer.py`, `test_json_flattener.py`, `test_profiler.py`, `test_sampler.py` still pass
