# Unique non-PK integer columns can produce duplicate values during generation

**Status:** Open  
**Assignee:** Unassigned  
**Scope:** Out of scope for the MongoDB connector PR  

## Summary

When a column is statistically (or otherwise) unique but is not marked as a primary key, and its values are integers, the generation engine does not guarantee uniqueness. Generated rows can contain duplicate integers for that column even though profiling correctly detected that every source value was distinct. That hard uniqueness failure caps the overall quality score at 25.0 and surfaces a diagnostic warning naming the column.

## How it was found

Discovered via MongoDB's `sample_mflix.theaters.theaterId` field during MongoDB connector testing — profiling correctly marked it as statistically unique (`distinct=1564` via `coll.distinct()`), but generation still produced duplicate values, capping the quality score at 25.0 with diagnostic warning `theaters.theaterId: uniqueness violated in generated data`.

## Root cause

In `column_generators.py`, only primary-key columns get a dedicated unique-value generator (`SequentialPkGenerator`). Unique non-PK columns route through `build_value_generator`; unique floats get `StratifiedUniqueNumericGenerator`, but unique integers are excluded from that path (`not profile.is_integer` check) and fall through to `NumericQuantileGenerator`, which samples the quantile CDF and can produce collisions when the value range is sparse relative to distinct count.

Relevant factory logic:

```python
# build_value_generator — numerical branch
if is_numerical(lb_type):
    gen = _numeric_generator(profile)
    if profile.uniqueness and profile.quantiles and not profile.is_integer:
        return StratifiedUniqueNumericGenerator(
            profile.quantiles, stratify_rows,
        )
    return gen  # NumericQuantileGenerator — may collide for unique integers
```

Meanwhile, PK planning in the engine assigns `role="pk"` only when `FieldInfo.is_primary_key` is true, which routes integers through `build_pk_generator` → `SequentialPkGenerator` (unique by construction). A unique business key like `theaterId` never takes that path.

Quality scoring then tracks uniqueness for value columns with `profile.uniqueness` set; on collision it emits the warning and applies the hard-violation cap (`overall = min(overall, 25.0)`).

## Scope

Not MongoDB-specific — this is a shared generation-engine gap (`column_generators.py`) that would affect any connector (Postgres, MySQL, Snowflake, SQLite) generating from a unique non-PK integer column. It likely hasn't surfaced before because most tested unique integer columns were PKs, or unique fields were strings.

MongoDB made the gap easy to hit because introspect only marks `_id` as primary/unique; other unique business keys rely entirely on statistical uniqueness from the profiler, which works correctly and then exposes the generation hole.

## Suggested fix direction

Add a dedicated unique-integer generator path for non-PK columns, gated on `profile.uniqueness` and `profile.is_integer`, similar in spirit to how `StratifiedUniqueNumericGenerator` already handles unique floats — or extend `SequentialPkGenerator`'s approach to non-PK unique integers.

Ideas to evaluate:

1. **Sequential / offset unique integers** — emit `min + batch_start + i` (or a density-aware permutation over a sufficiently large domain) when `uniqueness` is set and `is_integer` is true.
2. **Stratified then snap with collision avoidance** — reuse stratified CDF indices but assign distinct integers (e.g. rank within the target range) so distribution shape is preserved without duplicates.
3. **Reuse PK strategy for unique non-PK integers** — when `pk_strategy == "sequential"` (already derived by `derive_generation_hints` for dense integer unique columns), use the sequential generator even if the column is not a schema PK.

Any fix should keep scaled-up runs (`target_rows > profiled rows`) collision-free, matching the existing contract for unique float/string generators.

## Status

Open, unassigned, out of scope for the MongoDB connector PR.
