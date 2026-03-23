# SynthLayer — LLM-Powered JSON/VARIANT Synthesis

**Phase:** 3.2
**Feature:** OpenAI-based synthetic data generation for semi-structured (JSON/VARIANT) columns
**Status:** Ready for implementation
**Depends on:** [Semi-Structured JSON Synthesis Spec](semi-structured-json-synthesis.md) (Phase 3.1)
**Branch:** `use_llm_for_json`

---

## Problem

The Phase 3.1 flatten-reconstruct pipeline decomposes JSON into independent virtual scalar columns. SDV generates each virtual column in isolation, so the reassembled JSON loses semantic coherence — key-value pairs that should co-occur realistically are generated independently. Examples of broken output:

- `browser: "Safari"` paired with `os: "Windows"` (Safari does not run on Windows)
- `city: "Tokyo"` with `country: "Brazil"`
- `utm.source: "google"` with `utm.medium: "email"` (Google is not an email source)

This is inherent to SDV's column-independence model. Virtual columns share no joint distribution with each other inside SDV — the HMA copula models marginals, not conditional dependencies across 50+ virtual columns from a single JSON blob.

### User Story

> As a data engineer, I want synthetic JSON/VARIANT columns where the key-value pairs are semantically coherent — browser matches OS, city matches country, UTM parameters are internally consistent — so that downstream ML models and analytics pipelines produce realistic results against the synthetic data.

---

## Approach: Parallel Generation with Post-Merge

SDV generates flat/relational columns exactly as today (Phase 3.0). A new `LLMJsonGenerator` produces JSON columns separately using OpenAI structured outputs. The two are merged into the final DataFrames.

The existing `JsonColumnSchema` profile metadata (key paths, types, cardinality, top values, presence rates) from Phase 3.1 serves as prompt context — no new profiling SQL is needed.

```
┌─────────────────────────────────────────────────────────────────────────┐
│                          PROFILING PHASE                                │
│                                                                         │
│  Existing profiler (unchanged)                                          │
│  → Flat column stats (min, max, cardinality, etc.)                     │
│  → JsonColumnSchema via LATERAL FLATTEN (key paths, types, top values) │
└────────────────────────────────┬────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                          SAMPLING PHASE                                 │
│                                                                         │
│  Existing sampler + NEW: preserve raw JSON samples before flattening   │
│  → Flat columns DataFrame (flattened as before for SDV)                │
│  → Raw JSON samples saved for few-shot prompting (5 per JSON column)   │
└────────────────────────────────┬────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                         SDV TRAINING PHASE                              │
│                                                                         │
│  JSON columns with discovered schemas are SKIPPED in SDV metadata      │
│  → No virtual columns registered; SDV sees only flat/relational cols   │
│  → HMASynthesizer.fit() trains on flat data only                       │
│  → JSON few-shot samples stored for LLM prompting                     │
└────────────────────────────────┬────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                        GENERATION PHASE                                 │
│                                                                         │
│  Step A: SDV generates synthetic flat data (unchanged)                  │
│  Step B: LLMJsonGenerator produces JSON columns via OpenAI API         │
│    - Prompt built from JsonColumnSchema (types, top values, presence)   │
│    - Few-shot examples from sampled JSON values                         │
│    - Context columns from synthetic flat data (for semantic consistency)│
│    - Batched API calls (50 rows per request, concurrent)               │
│  Step C: JSON columns merged into synthetic DataFrames                  │
└─────────────────────────────────────────────────────────────────────────┘
```

### Why Not Modify the Existing Reconstruct Step?

Feeding SDV's independently generated virtual column values as "hints" to an LLM would be wasteful. The LLM must understand the full JSON structure anyway, and SDV's virtual column values add noise rather than signal (they are already semantically incoherent — the exact problem we are solving). Generating JSON from scratch with profile metadata as context produces better results at equal token cost.

### Why Keep JSON Schema Profiling?

`discover_json_schema()` from Phase 3.1 provides excellent aggregate metadata — key paths, types, cardinality, presence rates, top values with frequencies. This becomes the backbone of the LLM prompt. No code is thrown away; the profiler output is reused as-is.

---

## API Key Requirement

The OpenAI API key is **required** when any selected table contains JSON/VARIANT columns with discovered schemas (i.e., high-cardinality JSON that would have been flattened in Phase 3.1).

If the API key is not configured in `Settings`, the pipeline raises a `ConnectorError` with a clear message:

```
Synthesis requires an OpenAI API key for JSON/VARIANT column generation.
Set the OPENAI_API_KEY environment variable.
```

This check occurs early in the pipeline (before training), so the user gets immediate feedback rather than a failure mid-generation.

Low-cardinality JSON columns (distinct count <= 50) continue to use categorical treatment via SDV — no API key needed for those.

---

## Implementation

### 1. Configuration — `app/core/config.py`

Add to `Settings`:

```python
openai_api_key: str | None = None
openai_model: str = "gpt-4o-mini"
openai_max_concurrent: int = 5
llm_batch_size: int = 50
llm_include_few_shot: bool = True
```

All are read from environment variables via pydantic-settings (e.g., `OPENAI_API_KEY`, `OPENAI_MODEL`).

### 2. LLM JSON Generator — `app/connectors/snowflake/llm_json.py` (new file)

#### Class: `LLMJsonGenerator`

```python
class LLMJsonGenerator:
    """Generates synthetic JSON column values using OpenAI structured outputs.

    Lifecycle:
        1. Instantiate with API key and model config.
        2. Call generate_json_column() for each JSON column in a table.
        3. Returns a pd.Series of JSON strings, one per row.
    """

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o-mini",
        max_concurrent: int = 5,
        batch_size: int = 50,
    ) -> None: ...

    def generate_json_column(
        self,
        schema: JsonColumnSchema,
        num_rows: int,
        context_df: pd.DataFrame | None = None,
        few_shot_samples: list[dict] | None = None,
    ) -> pd.Series: ...
```

#### Prompt Building — `_build_prompt()`

Constructs the system and user messages from `JsonColumnSchema` metadata:

**System message:**

```
You are a synthetic data generator. You produce realistic JSON objects
that match a given schema. Each object must be internally consistent —
related fields should have values that make sense together.
Return ONLY a JSON object with a key "rows" containing an array of objects.
```

**User message (per batch):**

```
Generate {batch_size} JSON objects matching this schema:

Fields:
- browser (string, categorical, 100% present): "Chrome" (45%), "Safari" (30%), "Firefox" (15%), "Edge" (10%)
- os (string, categorical, 100% present): "macOS" (40%), "Windows" (35%), "iOS" (15%), "Android" (10%)
- utm.source (string, categorical, 85% present): "google" (50%), "facebook" (20%), "twitter" (15%), "direct" (15%)
- utm.medium (string, categorical, 80% present): "cpc" (60%), "organic" (30%), "email" (10%)
- screen_width (number, 95% present): range approximately 320-3840
- page_title (string, high cardinality, 98% present): example values "Pricing", "Home", "About Us"

Examples:
{"browser": "Chrome", "os": "macOS", "utm": {"source": "google", "medium": "cpc"}, "screen_width": 1440, "page_title": "Pricing"}
{"browser": "Safari", "os": "iOS", "screen_width": 375, "page_title": "Home"}

Context (each generated object should be consistent with its corresponding row):
Row 0: country=US, plan=enterprise
Row 1: country=JP, plan=starter
...

Rules:
1. Respect the approximate frequency distribution for categorical fields.
2. For fields with presence < 100%, randomly omit the field from some objects at roughly the stated rate.
3. Related fields must be semantically consistent (e.g., Safari pairs with macOS/iOS, not Windows).
4. Do not copy the examples verbatim — generate new realistic variations.
```

The prompt is built programmatically from `JsonColumnSchema.fields`:
- Each `JsonFieldInfo` contributes one line in the "Fields" section
- `top_values` and `top_freqs` are formatted as frequency distributions
- `presence_rate` is included to guide key omission
- `value_type` determines the field description (categorical vs high-cardinality vs number vs boolean)

#### Batched Generation — `_generate_batches()`

- Split `num_rows` into chunks of `batch_size` (default 50)
- For each batch, construct a prompt with the corresponding context rows
- Use `asyncio.gather()` with `asyncio.Semaphore(max_concurrent)` to limit parallelism
- Each API call uses `response_format={"type": "json_object"}`
- Parse the response, extract the `"rows"` array, validate each object
- On parse failure or validation error: retry up to 2 times with exponential backoff
- Track cumulative `prompt_tokens` and `completion_tokens` across all batches

#### Response Validation — `_validate_batch()`

For each generated JSON object:
- Verify it is a dict (not a list, string, or null)
- Verify all required fields (presence_rate >= 0.95) are present
- Verify number fields contain numeric values
- Verify boolean fields contain boolean values
- Objects that fail validation are regenerated in a follow-up batch

#### Context Column Selection — `_select_context_columns()`

From the synthetic flat DataFrame, select up to 5 columns likely to correlate with JSON content:
- Categorical columns with low cardinality (they provide meaningful context like "country", "plan")
- Skip primary keys, foreign keys, and high-cardinality text columns (they add noise to the prompt)
- If no suitable columns exist, skip context injection

#### Token Tracking

After all batches complete, return a `GenerationStats` dataclass alongside the Series:

```python
@dataclass
class GenerationStats:
    total_prompt_tokens: int
    total_completion_tokens: int
    total_api_calls: int
    failed_batches: int
    model: str
```

These stats are surfaced in `SynthesisResult.diagnostic_warnings`.

### 3. JSON Sample Preservation — `app/connectors/snowflake/sampler.py` and `app/connectors/sqlite/sampler.py`

Currently `flatten_json_column()` drops the original JSON column. Before flattening, preserve raw samples for few-shot prompting.

**Changes to `SnowflakeSampler.sample_tables()` and `SQLiteSampler.sample_tables()`:**

Before the `flatten_json_column()` call in the post-sampling loop:

```python
json_samples: dict[str, list[dict]] = {}
for col_name, js in table_json_schemas.items():
    if col_name in df.columns:
        raw_values = df[col_name].dropna().head(5).tolist()
        parsed = [json.loads(v) if isinstance(v, str) else v for v in raw_values if v]
        json_samples[col_name] = [p for p in parsed if isinstance(p, dict)]
```

Store on `TableSample`:

```python
@dataclass
class TableSample:
    table_name: str
    schema_name: str
    database: str
    data: pd.DataFrame
    json_samples: dict[str, list[dict]] = field(default_factory=dict)  # NEW
```

The `json_samples` field is defined in `app/connectors/snowflake/sampler.py` where `TableSample` lives. If `llm_include_few_shot` is `False` in settings, this field remains empty (no real data sent to OpenAI).

### 4. Synthesizer Changes — `app/connectors/snowflake/synthesizer.py`

#### Constructor

Add `llm_generator` parameter:

```python
class SDVSynthesizer(BaseSynthesizer):
    def __init__(
        self,
        datasets: list["Dataset"],
        relationships: list["Relationship"],
        profiles: list["TableProfile"] | None = None,
        llm_generator: "LLMJsonGenerator | None" = None,  # NEW
    ) -> None:
        ...
        self._llm_generator = llm_generator
        self._json_few_shot: dict[str, dict[str, list[dict]]] = {}
```

#### `_build_metadata()` — line 150 branch

When `self._llm_generator is not None`, the JSON column branch skips virtual column registration entirely:

```python
if base_type in _JSON_LB_TYPES and f.name in table_json_schemas:
    if self._llm_generator is not None:
        # LLM handles this column — skip it in SDV metadata
        continue
    # Existing virtual column registration for non-LLM path...
    js = table_json_schemas[f.name]
    for fi in js.fields:
        ...
```

The JSON column is invisible to SDV. No virtual columns are registered.

#### `train()` — preserve few-shot samples

Before deleting sample DataFrames, extract and store few-shot JSON samples:

```python
def train(self, samples: list["TableSample"]) -> None:
    ...
    # Preserve JSON few-shot samples for LLM prompting
    if self._llm_generator is not None:
        for sample in samples:
            if sample.json_samples:
                self._json_few_shot[sample.table_name] = sample.json_samples
    ...
    # Existing: fit HMASynthesizer, then del samples
```

#### `generate()` — LLM path replaces reconstruct

```python
def generate(self, scale: float = 1.0) -> SynthesisResult:
    ...
    synthetic_data = self._synthesizer.sample(scale=scale)
    synthetic_data = self._enforce_constraint_pairs(synthetic_data)

    if self._llm_generator is not None:
        synthetic_data = self._generate_json_via_llm(synthetic_data)
    else:
        synthetic_data = self._reconstruct_json_columns(synthetic_data)
    ...
```

New method `_generate_json_via_llm()`:

```python
def _generate_json_via_llm(
    self, synthetic_data: dict[str, pd.DataFrame],
) -> dict[str, pd.DataFrame]:
    """Generate JSON columns via LLM for all tables with JSON schemas."""
    for table_name, schemas in self._json_schemas.items():
        if table_name not in synthetic_data:
            continue
        df = synthetic_data[table_name]
        few_shot = self._json_few_shot.get(table_name, {})

        for col_name, js in schemas.items():
            json_series = self._llm_generator.generate_json_column(
                schema=js,
                num_rows=len(df),
                context_df=df,
                few_shot_samples=few_shot.get(col_name),
            )
            df[js.column_name] = json_series

        synthetic_data[table_name] = df
    return synthetic_data
```

### 5. API Key Validation — `app/connectors/snowflake/synthesizer.py`

In `_build_metadata()`, after iterating all fields, check if any JSON columns with schemas exist but no LLM generator is available:

```python
def _build_metadata(self) -> tuple[Any, list[Any]]:
    ...
    # After field iteration: enforce API key requirement
    has_llm_json_columns = any(
        bool(schemas) for schemas in self._json_schemas.values()
    )
    if has_llm_json_columns and self._llm_generator is None:
        raise ConnectorError(
            "Synthesis requires an OpenAI API key for JSON/VARIANT column generation. "
            "Set the OPENAI_API_KEY environment variable.",
        )
    ...
```

This raises early — before training begins — so the user gets immediate feedback.

### 6. Pipeline Orchestration — `app/api/synthetic.py`

In `_run_synthesis_pipeline()`, instantiate the LLM generator when configured:

```python
from app.core.config import settings

# After profiling, before training:
llm_generator = None
if settings.openai_api_key:
    from app.connectors.snowflake.llm_json import LLMJsonGenerator
    llm_generator = LLMJsonGenerator(
        api_key=settings.openai_api_key,
        model=settings.openai_model,
        max_concurrent=settings.openai_max_concurrent,
        batch_size=settings.llm_batch_size,
    )

synthesizer = SDVSynthesizer(
    datasets=datasets,
    relationships=active_rels,
    profiles=profiles,
    llm_generator=llm_generator,  # NEW
)
```

Add progress message when LLM generation is happening:

```python
if llm_generator and any(p.json_schemas for p in profiles):
    update("Generating JSON columns via LLM…")
```

### 7. Dependencies — `pyproject.toml`

Add to `[project.optional-dependencies]`:

```toml
connectors = [
    "sdv>=1.12",
    "pandas>=2.0",
    "openai>=1.30",  # NEW
]
```

### 8. Frontend Changes

None. The generation pipeline is transparent to the frontend — same `SynthesisRequest`, same polling, same download. LLM-related diagnostics (token usage, model used) appear in the existing `diagnostic_warnings` array displayed by `SynthesisPanel.tsx`.

---

## Privacy Considerations

| Concern | Mitigation |
|---|---|
| LLM prompts expose real data | Prompts contain only aggregate statistics (top values, frequencies, cardinality) from `discover_json_schema()` — the same aggregate data already computed in Phase 3.1. No individual row-level data in prompts. |
| Few-shot examples expose real data | Few-shot examples are drawn from the sampled data (5 per column). These are sent to OpenAI. Set `LLM_INCLUDE_FEW_SHOT=false` to disable this for sensitive datasets. When disabled, the LLM relies solely on schema statistics and field descriptions. |
| OpenAI retains training data | Use OpenAI's API (not ChatGPT). API data is not used for model training per OpenAI's data usage policy. For enterprise deployments, use Azure OpenAI with data residency guarantees. |
| Generated JSON contains real values | Generated JSON is fabricated by the LLM based on statistical profiles, not copied from real data. Categorical values (browser names, country codes) are inherently public knowledge. High-cardinality fields (URLs, page titles) are LLM-invented. |

---

## Edge Cases

| Scenario | Handling |
|---|---|
| No JSON columns in selected tables | LLM generator is instantiated but never called. No API calls made. No cost incurred. |
| JSON column is entirely NULL | Skip LLM generation for that column. Synthetic column is all NULL (existing behavior). |
| JSON column has <= 50 distinct values | Treated as categorical by SDV (existing behavior). No LLM involved. No API key required. |
| OpenAI API returns malformed JSON | Retry up to 2 times with exponential backoff. If still malformed, fill affected rows with `null` and add a diagnostic warning. |
| OpenAI API rate limit hit | `asyncio.Semaphore` limits concurrent requests. On 429 response, exponential backoff with jitter. Max 3 retries per batch. |
| OpenAI API key is invalid | The first API call fails with an auth error. Pipeline raises `ConnectorError` with a clear message. |
| Very large tables (100k+ synthetic rows) | 100k rows / 50 per batch = 2000 API calls. At 5 concurrent, this takes ~400 API round-trips. With gpt-4o-mini at ~500ms per call, total ~200s (3.3 min). Token cost ~$2-5 depending on JSON complexity. Diagnostic warnings include total token count and estimated cost. |
| Multiple JSON columns in one table | Each JSON column is generated independently. Context columns from the flat data are shared. |
| `LLM_INCLUDE_FEW_SHOT=false` | No real JSON values in prompts. LLM generates based solely on schema statistics (field names, types, top values from aggregate profiling, presence rates). Quality may be slightly lower but privacy is maximized. |

---

## Files Changed

```
backend/app/connectors/snowflake/
├── llm_json.py             [NEW]  LLMJsonGenerator, prompt building, batched generation
├── synthesizer.py           [MOD]  Accept llm_generator, skip virtual cols, call LLM in generate()
├── sampler.py               [MOD]  Preserve raw JSON samples before flattening

backend/app/connectors/sqlite/
├── sampler.py               [MOD]  Same JSON sample preservation as Snowflake sampler

backend/app/core/
├── config.py                [MOD]  Add OpenAI settings (api_key, model, max_concurrent, etc.)

backend/app/api/
├── synthetic.py             [MOD]  Instantiate LLMJsonGenerator, pass to SDVSynthesizer

backend/
├── pyproject.toml           [MOD]  Add openai>=1.30 to connectors extra

tests/synthetic/
├── test_llm_json.py         [NEW]  Unit tests for LLMJsonGenerator
├── test_synthesizer_llm.py  [NEW]  Integration tests for LLM + SDV merge
```

---

## Out of Scope

- Custom prompt templates (the prompt is built programmatically from `JsonColumnSchema`)
- Non-OpenAI LLM providers (Anthropic, local models) — architecture supports swapping but only OpenAI is implemented
- Per-field privacy rules (e.g., "always mask this JSON key") — all fields use the same generation strategy
- Array-valued JSON fields (arrays are excluded from `JsonColumnSchema` by the existing Phase 3.1 profiler)
- Streaming generation progress per batch (the job reports a single "Generating JSON columns via LLM" stage)
- Cost budgets or token limits (the user controls cost via `OPENAI_MODEL` choice and row counts)
