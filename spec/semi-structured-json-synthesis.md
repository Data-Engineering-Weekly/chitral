# SynthLayer – Semi-Structured JSON Column Synthesis

**Phase:** 3.1  
**Feature:** Synthetic Data Generation for Semi-Structured (JSON) Columns  
**Status:** Ready for implementation  
**Depends on:** [Synthetic Data Generation Spec](synthetic-data.md)

---

## Overview

The current synthetic data pipeline (Phase 3) treats JSON/VARIANT/OBJECT/ARRAY columns as opaque `categorical` values. SDV memorizes and replays entire JSON strings from the training sample — producing exact copies of real data rather than statistically faithful synthetic values. This is both a **privacy risk** (real JSON payloads leak into output) and a **quality issue** (high-cardinality JSON blobs make categorical modeling degenerate).

This spec extends the pipeline to **decompose semi-structured columns into virtual scalar columns**, let SDV model each sub-field individually, then **reconstruct** the JSON after synthesis.

### Motivating Example

An `events` table with the following schema:

| Column | Type |
|---|---|
| `event_id` | UUID (PK) |
| `user_id` | UUID (FK → users) |
| `site_id` | VARCHAR |
| `properties` | VARIANT / JSON |

Where `properties` contains nested JSON like:

```json
{
  "browser": "Chrome",
  "page_title": "Pricing",
  "referrer": "https://google.com/search?q=synthlayer",
  "utm": {
    "source": "google",
    "medium": "cpc",
    "campaign": "spring_2026"
  },
  "screen_width": 1440
}
```

The current pipeline maps `properties` → `categorical` sdtype, causing SDV to treat each unique JSON blob as a discrete category. With millions of distinct blobs, this produces nonsensical output.

### User Story

> As a data engineer, I want synthetic data for my events table where the `properties` column contains realistic, structurally valid JSON — with each sub-field (browser, page_title, utm.source, etc.) synthesized according to its own statistical distribution — so that downstream analytics pipelines work correctly against the synthetic data.

---

## Approach: Flatten → Synthesize → Reconstruct

```
┌─────────────────────────────────────────────────────────────────────────┐
│                          PROFILING PHASE                                │
│                                                                         │
│  Snowflake LATERAL FLATTEN (aggregate SQL, no row data extracted)        │
│  → Discovers key paths, types, presence rates, per-key cardinality      │
│  → Produces JsonColumnSchema (full-table truth)                         │
└────────────────────────────────┬────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                          SAMPLING PHASE                                 │
│                                                                         │
│  Standard 10k random sample (existing SnowflakeSampler, unchanged)      │
│  → JSON column parsed + flattened into virtual columns                  │
│  → "properties" becomes "properties__browser", "properties__utm__source"│
│  → Original JSON column dropped from DataFrame                          │
└────────────────────────────────┬────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                         SDV SYNTHESIS PHASE                             │
│                                                                         │
│  Virtual columns registered in MultiTableMetadata with proper sdtypes   │
│  → HMASynthesizer.fit() learns per-field distributions + correlations   │
│  → HMASynthesizer.sample() generates synthetic virtual columns          │
└────────────────────────────────┬────────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                       RECONSTRUCTION PHASE                              │
│                                                                         │
│  Virtual columns reassembled into nested JSON dicts                      │
│  → NaN values omitted (key absent from that row, respecting presence)   │
│  → Serialized to JSON string in the output DataFrame                    │
│  → Virtual columns dropped from final output                            │
└─────────────────────────────────────────────────────────────────────────┘
```

For the example `properties` column above, the pipeline produces:

| Original Column | Virtual Columns Created | SDV sdtype | Rationale |
|---|---|---|---|
| `properties` (dropped) | `properties__browser` | `categorical` | Low cardinality (~10 browsers) |
| | `properties__page_title` | `text` | High cardinality (many page titles) |
| | `properties__referrer` | `text` | High cardinality (URLs) |
| | `properties__utm__source` | `categorical` | Low cardinality (~20 sources) |
| | `properties__utm__medium` | `categorical` | Low cardinality (~5 mediums) |
| | `properties__utm__campaign` | `text` | High cardinality |
| | `properties__screen_width` | `numerical` | Numeric values |

Each virtual column goes through the same sdtype classification logic already used for regular scalar columns (cardinality ratio threshold, type inference), grounded in full-table statistics from the aggregate LATERAL FLATTEN profile.

---

## Sampling Strategy: Options Considered

The core challenge for semi-structured columns is that traditional scalar profiling techniques (MIN, MAX, STDDEV, COUNT DISTINCT) don't apply to the JSON blob as a whole. The synthesis pipeline must understand the internal structure of the JSON — which keys exist, their types, and their value distributions. This raises the question: what sampling strategy should feed the SDV training phase?

Three options were evaluated.

### Option A: Standard Random Sample + Aggregate LATERAL FLATTEN Profiling

Use the existing 10k random sample unchanged for SDV training. Add a single aggregate `LATERAL FLATTEN` query against the full table to discover the complete JSON schema (key paths, types, presence rates, per-key cardinality, top-N categorical values). The aggregate profile provides full-table truth for schema and statistics; the random sample provides representative values for SDV training.

**Performance:** One additional aggregate query (~2–5s on large tables). No change to the existing sampling pipeline.

**Statistical fidelity:** The random sample preserves the natural joint distribution across all columns. No oversampling bias is introduced. Keys with ≥1% presence appear in ~100+ sample rows — sufficient for SDV. Keys with <0.1% presence may have 0–1 rows in the sample, but their absence from synthetic data is statistically correct (they are genuinely rare). The aggregate profile's `presence_rate` is used to set `null_frequency` on each virtual column, ensuring SDV knows the correct nullability even when the sample has limited examples of rare keys.

### Option B: Schema-Informed Augmented Sample

Run the same aggregate LATERAL FLATTEN profiling as Option A. Then supplement the random sample with targeted rows for rare JSON shapes: `SELECT * FROM events WHERE properties:rare_key IS NOT NULL ORDER BY RANDOM() LIMIT 500`, one query per rare key. Merge supplemental rows into the main sample (deduplicated by PK).

**Performance:** One aggregate query + N supplemental queries (one per rare key, N typically 3–10). Adds ~5–15s.

**Statistical fidelity:** Better coverage of rare JSON shapes, but introduces sampling bias. If `experiment.variant` appears in 0.5% of real rows but 500 supplemental rows are injected into a 10k sample, SDV sees it at ~5% frequency — a 10x overrepresentation. SDV does not natively support sample weights, so this distortion propagates into the synthetic output. Correcting for it would require post-hoc rebalancing, which adds complexity and is error-prone.

### Option C: Shape-Stratified Sampling

Discover distinct JSON "shapes" (distinct key-set combinations) via aggregate SQL, then sample proportionally from each shape group with a minimum floor per shape.

```sql
-- Shape discovery (expensive on large tables)
SELECT ARRAY_TO_STRING(ARRAY_AGG(DISTINCT f.key) WITHIN GROUP (ORDER BY f.key), ',') AS shape,
       COUNT(*) AS row_count
FROM events, LATERAL FLATTEN(input => properties) f
GROUP BY event_id
```

**Performance:** The shape discovery query is expensive — it requires a per-row LATERAL FLATTEN followed by aggregation, effectively a full table scan. On a 100M-row table, this can take 30s+. Then M stratified sample queries follow.

**Statistical fidelity:** Best coverage of all structural variants, but shares Option B's oversampling problem for rare shapes. Additionally, the shape-discovery query can return thousands of distinct shapes (combinatorial explosion of optional keys), making stratified sampling impractical.

### Decision: Option A

Option A is chosen because:

1. **No sampling bias.** The random sample preserves the natural joint distribution. SDV learns correct co-occurrence rates between JSON sub-fields and correct correlations between JSON sub-fields and other table columns (e.g., `properties.browser` correlated with `site_id`). Options B and C introduce deliberate oversampling of rare structures, which distorts these correlations.

2. **Full-table truth where it matters.** The aggregate LATERAL FLATTEN profile gives exact schema information (key paths, types, presence rates, per-key cardinality) from the complete table — not estimated from a sample. This is the JSON equivalent of what the scalar profiler does with COUNT DISTINCT, MIN, MAX. The profile configures the virtual columns' sdtypes and null frequencies with ground truth.

3. **Minimal performance overhead.** One aggregate query added to the existing pipeline. No change to the sampler. The additional latency is ~2–5s regardless of table size.

4. **Rare keys are handled correctly.** A key with 0.01% presence is supposed to be nearly absent from both real and synthetic data. Having it missing from the training sample is statistically faithful, not a deficiency. The aggregate profile still records its existence and presence rate — the virtual column is configured with the correct `null_frequency`, and SDV will produce the key at approximately the right (very low) rate.

5. **Simplicity.** No new sampling modes, no weight correction, no post-hoc rebalancing. The existing `SnowflakeSampler` is used unchanged. The only new query is the aggregate LATERAL FLATTEN in the profiler.

---

## Implementation

### New File: `backend/app/connectors/snowflake/json_flattener.py`

This module contains the core logic for JSON schema discovery, DataFrame flattening, and post-synthesis reconstruction.

#### Data Structures

```python
@dataclass
class JsonFieldInfo:
    key_path: str           # dot-separated path, e.g. "utm.source"
    value_type: str         # "string" | "number" | "boolean" | "mixed"
    presence_rate: float    # fraction of non-null JSON rows containing this key (0.0–1.0)
    distinct_count: int     # approximate distinct values for this key path
    top_values: list[str]   # top-N most frequent values (for categorical detection)
    top_freqs: list[float]  # corresponding frequencies

@dataclass
class JsonColumnSchema:
    column_name: str                # original column name, e.g. "properties"
    total_json_rows: int            # rows where the JSON column is not null
    fields: list[JsonFieldInfo]     # discovered leaf fields
    virtual_col_prefix: str         # e.g. "properties__" — prepended to flattened column names
```

#### `discover_json_schema()`

Runs a single aggregate query against the full Snowflake table using `LATERAL FLATTEN(recursive => true)` to discover all leaf key paths, their types, presence rates, and cardinality.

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
LIMIT 200
```

For each discovered key path with `value_type` in (`VARCHAR`, `INTEGER`, `DOUBLE`) and `presence_rate >= 0.01`, a follow-up aggregate query fetches the top-20 values:

```sql
SELECT GET_PATH("{json_col}", '{key_path}')::VARCHAR AS val, COUNT(*) AS freq
FROM "{database}"."{schema}"."{table}"
WHERE GET_PATH("{json_col}", '{key_path}') IS NOT NULL
GROUP BY val
ORDER BY freq DESC
LIMIT 20
```

This is analogous to the scalar profiler's top-category query for low-cardinality VARCHAR columns. The queries are batched: key paths with the same value type can share a single query using conditional aggregation.

**Guardrails:**

| Parameter | Default | Purpose |
|---|---|---|
| Max recursion depth | 3 levels | Prevents explosion on deeply nested JSON |
| Min presence rate | 1% | Keys below this are too rare to model meaningfully |
| Max virtual columns per JSON column | 50 | Prevents SDV metadata explosion |
| Max key paths to profile | 200 | Bounds the aggregate query result set |

Returns: `JsonColumnSchema` populated with `JsonFieldInfo` entries for each qualifying leaf key path.

#### `flatten_json_column(df, schema)`

Takes a sampled DataFrame and replaces a JSON column with virtual scalar columns.

```python
def flatten_json_column(df: pd.DataFrame, schema: JsonColumnSchema) -> pd.DataFrame:
    """
    Replace a JSON column with virtual scalar columns based on the discovered schema.

    Steps:
        1. Parse JSON strings into Python dicts (handles both str and dict inputs)
        2. Use pd.json_normalize() to flatten nested dicts into dot-separated columns
        3. Rename columns: "utm.source" → "properties__utm__source"
        4. Keep only key paths present in the schema (drop undiscovered paths)
        5. Cast virtual columns to appropriate pandas dtypes based on JsonFieldInfo.value_type
        6. Drop the original JSON column
        7. Fill missing keys with NaN (nullable virtual columns)

    Returns:
        DataFrame with JSON column replaced by virtual columns.
    """
```

The double-underscore separator (`__`) is chosen because:
- Dots conflict with pandas column access syntax
- Single underscores conflict with real column names
- Double underscores are unlikely to appear in real column names and are visually distinct

#### `reconstruct_json_column(df, schema)`

After SDV synthesis, reassembles virtual columns back into a JSON column.

```python
def reconstruct_json_column(df: pd.DataFrame, schema: JsonColumnSchema) -> pd.DataFrame:
    """
    Reassemble virtual columns into a nested JSON column.

    Steps:
        1. For each row, collect all virtual columns with the schema's prefix
        2. Split column names on "__" to rebuild nested dict structure
        3. Omit keys where the virtual column value is NaN (respects presence rate)
        4. Serialize the dict to a JSON string
        5. Assign to the original column name
        6. Drop all virtual columns

    Returns:
        DataFrame with virtual columns replaced by the original JSON column.
    """
```

### Modified File: `backend/app/connectors/snowflake/profiler.py`

**Changes:**

1. Add `json_schemas` field to `TableProfile`:

```python
@dataclass
class TableProfile:
    table_name: str
    schema_name: str
    database: str
    total_rows: int
    columns: list[ColumnProfile]
    json_schemas: dict[str, JsonColumnSchema] = field(default_factory=dict)
```

2. In `_profile_column()`, when the column's SynthLayer type is `JSON` (i.e., Snowflake VARIANT/OBJECT/ARRAY), call `discover_json_schema()` and store the result in `TableProfile.json_schemas[column_name]`.

3. The existing scalar profiling for the JSON column (null count, distinct count) still runs — it provides the overall null rate of the JSON column itself (how many rows have `properties IS NULL`).

### Modified File: `backend/app/connectors/snowflake/sampler.py`

**Changes:**

After fetching the sample DataFrame, check whether any columns have a corresponding `JsonColumnSchema` in the table's profile. For each such column, call `flatten_json_column()` to replace it with virtual columns before returning the `TableSample`.

The `sample_table()` and `sample_tables()` methods gain an optional `json_schemas` parameter:

```python
def sample_table(
    self,
    database: str,
    schema: str,
    table: str,
    max_rows: int = 10_000,
    estimated_row_count: int | None = None,
    json_schemas: dict[str, JsonColumnSchema] | None = None,  # NEW
) -> TableSample:
```

If `json_schemas` is provided and contains an entry for a column in the fetched DataFrame, that column is flattened before the `TableSample` is returned. The `json_schemas` dict is passed through on the `TableSample` so the synthesizer can reconstruct later.

### Modified File: `backend/app/connectors/snowflake/synthesizer.py`

**Changes to `_build_metadata()`:**

When iterating over dataset fields, if a field has `data_type = "JSON"` and a corresponding `JsonColumnSchema` exists in the profile:

1. **Skip** registering the original JSON column in SDV metadata.
2. **Register each virtual column** from the schema. The sdtype for each virtual column is determined by the same `_resolve_sdtype_and_constraints()` logic used for regular columns, using the `JsonFieldInfo` to provide type and cardinality information:
   - `value_type = "string"` + low cardinality → `categorical`
   - `value_type = "string"` + high cardinality → `text`
   - `value_type = "number"` → `numerical`
   - `value_type = "boolean"` → `boolean`
3. Set `null_frequency` on each virtual column based on `1 - presence_rate` from the profile (full-table truth).

**Changes to `generate()`:**

After SDV produces synthetic DataFrames, for each table that had JSON columns:

1. Call `reconstruct_json_column()` to reassemble virtual columns into JSON.
2. The final output DataFrame has the original column name with JSON string values.

### Modified File: `backend/app/connectors/snowflake/transformer.py`

No changes. The type mapping `VARIANT/OBJECT/ARRAY → JSON` is correct and unchanged.

---

## Privacy Guarantees

| Concern | Mitigation |
|---|---|
| JSON schema discovery exposes real data | `discover_json_schema()` uses aggregate SQL only — GROUP BY key path with COUNT/COUNT DISTINCT. No individual JSON values leave Snowflake during profiling. Top-N values are aggregate frequencies, same as existing categorical profiling. |
| Virtual columns contain real values | Virtual columns are part of the existing row sample (already held in memory, deleted after training). No additional privacy surface. They go through the same sdtype classification: high-cardinality text fields use SDV's TextSynthesizer, which fabricates values. |
| Reconstructed JSON contains real data | The JSON is reconstructed from SDV-synthesized virtual column values, not from the original sample. If `properties__browser` is categorical with values `["Chrome", "Firefox", "Safari"]`, SDV generates from that distribution — the values are category labels, not PII. High-cardinality fields (URLs, page titles) are synthesized as fabricated text. |

---

## Edge Cases

| Scenario | Handling |
|---|---|
| JSON column is entirely NULL | Skip flattening. Synthesize as a nullable column with null_frequency = 1.0. All synthetic values are NULL. |
| JSON column contains scalar values (not objects) | Skip flattening. Treat as categorical (existing behavior) — the "JSON" is just a wrapped scalar. |
| Heterogeneous key sets across rows | Each virtual column has its own `null_frequency` derived from `presence_rate`. Keys absent from a row produce NaN in the virtual column, which SDV models as the null distribution. Reconstruction omits NaN keys. |
| Mixed types for the same key path | If `properties.score` is sometimes a number and sometimes a string (reported by TYPEOF), `value_type = "mixed"` and the sdtype falls back to `text`. |
| Array values in JSON | Arrays are not individually flattened. The `LATERAL FLATTEN` query filters out arrays (`NOT IS_ARRAY(f.value)`). If a key path's value is always an array, it is excluded from virtual columns. The array is serialized as a JSON string and kept in the reconstructed JSON as-is from the sample. Future enhancement: model array length distribution and element distributions separately. |
| Deeply nested JSON (>3 levels) | The `LATERAL FLATTEN(recursive => true)` query's `LIMIT 200` and the max-depth guardrail (3 levels) bound the key path space. Paths deeper than 3 levels are excluded from virtual columns and treated as opaque values. |
| >50 discovered key paths | Capped at 50 virtual columns per JSON column, prioritized by presence rate (most common keys first). Remaining keys are dropped from the schema and will not appear in synthetic output. |
| JSON column has very low cardinality (<50 distinct blobs) | The existing categorical treatment is actually appropriate here. A heuristic check: if `ColumnProfile.distinct_count <= 50` for the JSON column, skip flattening and keep the categorical sdtype. |

---

## Testing

### Unit Tests (`tests/synthetic/test_json_flattener.py`)

- `discover_json_schema()` with mocked Snowflake: correct SQL issued, `JsonColumnSchema` populated with expected key paths, types, and presence rates
- `discover_json_schema()` respects max depth (4-level nested JSON → only 3 levels discovered)
- `discover_json_schema()` respects min presence rate (key at 0.5% filtered out when threshold is 1%)
- `discover_json_schema()` respects max virtual columns (60 keys discovered → top 50 by presence returned)
- `flatten_json_column()` on a DataFrame with nested JSON → correct virtual columns created, original column dropped
- `flatten_json_column()` with missing keys → NaN in virtual columns
- `flatten_json_column()` with mixed types → `value_type = "mixed"`, values cast to string
- `reconstruct_json_column()` round-trip: flatten then reconstruct produces structurally equivalent JSON
- `reconstruct_json_column()` omits keys where virtual column is NaN
- `reconstruct_json_column()` preserves nested structure (utm.source → `{"utm": {"source": "..."}}`)
- Low-cardinality JSON column (≤50 distinct blobs) → flattening skipped, categorical treatment preserved

### Integration with Synthesizer (`tests/synthetic/test_synthesizer.py`)

- JSON field with discovered schema → original column skipped in metadata, virtual columns registered
- Virtual column sdtype assignment: string + low cardinality → categorical, string + high cardinality → text, number → numerical
- Virtual column null_frequency set from `1 - presence_rate`
- After `generate()`, output DataFrame has original JSON column name with valid JSON strings
- No virtual columns remain in final output
- JSON column that is entirely NULL → column is NULL in synthetic output
- JSON column with ≤50 distinct values → treated as categorical, no flattening

---

## Files Changed

```
backend/app/connectors/snowflake/
├── json_flattener.py       [NEW]  JsonColumnSchema, discover/flatten/reconstruct
├── profiler.py             [MOD]  Add json_schemas to TableProfile, call discover_json_schema()
├── sampler.py              [MOD]  Accept json_schemas param, flatten JSON columns post-sample
└── synthesizer.py          [MOD]  Register virtual columns in metadata, reconstruct post-synthesis

tests/synthetic/
├── test_json_flattener.py  [NEW]  Unit tests for schema discovery, flatten, reconstruct
└── test_synthesizer.py     [MOD]  Add JSON virtual column integration tests
```

No new dependencies. The implementation uses `pandas.json_normalize()` (already available via the `pandas>=2.0` dependency) and Snowflake's built-in `LATERAL FLATTEN` / `TYPEOF` / `GET_PATH` functions.

---

## Out of Scope

- Modeling array elements individually (arrays serialized as JSON strings)
- JSON schema evolution detection (assumes schema is stable within a single generation run)
- Per-key privacy configuration (e.g., "always mask this JSON field")
- User-provided JSON schema hints (auto-discovery only)
- JSON columns in non-Snowflake connectors (Snowflake LATERAL FLATTEN is connector-specific)
