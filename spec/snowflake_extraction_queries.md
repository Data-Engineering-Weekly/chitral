# Snowflake Extraction Queries — Runbook

Run these queries in the Snowflake web UI (Worksheets) and download each result
as a CSV. Replace `{DATABASE}`, `{SCHEMA}`, and `{TABLE}` with your actual
values before executing.

---

## Prerequisites

Set your context once at the top of your worksheet:

```sql
USE ROLE <your_role>;
USE WAREHOUSE <your_warehouse>;
USE DATABASE <your_database>;
USE SCHEMA <your_schema>;
```

---

## Query 1: Table Schema

Run once per table. Download as `schema_{TABLE}.csv`.

```sql
SELECT
    c.COLUMN_NAME,
    c.DATA_TYPE,
    c.IS_NULLABLE,
    c.CHARACTER_MAXIMUM_LENGTH,
    c.NUMERIC_PRECISION,
    c.NUMERIC_SCALE,
    c.ORDINAL_POSITION,
    c.COMMENT,
    CASE
        WHEN tc.CONSTRAINT_TYPE = 'PRIMARY KEY' THEN TRUE
        ELSE FALSE
    END AS IS_PRIMARY_KEY
FROM {DATABASE}.INFORMATION_SCHEMA.COLUMNS c
LEFT JOIN {DATABASE}.INFORMATION_SCHEMA.CONSTRAINT_COLUMN_USAGE ccu
    ON  c.TABLE_SCHEMA  = ccu.TABLE_SCHEMA
    AND c.TABLE_NAME    = ccu.TABLE_NAME
    AND c.COLUMN_NAME   = ccu.COLUMN_NAME
LEFT JOIN {DATABASE}.INFORMATION_SCHEMA.TABLE_CONSTRAINTS tc
    ON  ccu.CONSTRAINT_SCHEMA = tc.CONSTRAINT_SCHEMA
    AND ccu.CONSTRAINT_NAME   = tc.CONSTRAINT_NAME
    AND tc.CONSTRAINT_TYPE    = 'PRIMARY KEY'
WHERE c.TABLE_CATALOG = '{DATABASE}'
  AND c.TABLE_SCHEMA  = '{SCHEMA}'
  AND c.TABLE_NAME    = '{TABLE}'
ORDER BY c.ORDINAL_POSITION;
```

---

## Query 2: Row Sample

Run once per table. Download as `{TABLE}.csv` (this is the file the import
script will load into SQLite).

```sql
SELECT *
FROM {DATABASE}.{SCHEMA}.{TABLE}
ORDER BY RANDOM()
LIMIT 10000;
```

Adjust `LIMIT` if you need more or fewer rows. 10,000 is a good default for
SDV training.

---

## Query 3: Column-Level Aggregate Stats (Optional)

These are optional — the SQLite profiler can recompute them from the sample
data. But if you want full-table truth (especially for large tables where the
sample is a small fraction), run these and download as
`profile_{TABLE}.csv`.

### 3a. Universal stats — one row per column

```sql
SELECT
    '{TABLE}'                                        AS table_name,
    cols.COLUMN_NAME                                 AS column_name,
    cols.DATA_TYPE                                   AS data_type,
    (SELECT COUNT(*) FROM {DATABASE}.{SCHEMA}.{TABLE}) AS total_rows,
    COUNT_IF(t.val IS NULL)                          AS null_count,
    COUNT(DISTINCT t.val)                            AS distinct_count
FROM (
    SELECT COLUMN_NAME
    FROM {DATABASE}.INFORMATION_SCHEMA.COLUMNS
    WHERE TABLE_CATALOG = '{DATABASE}'
      AND TABLE_SCHEMA  = '{SCHEMA}'
      AND TABLE_NAME    = '{TABLE}'
) cols
LEFT JOIN (
    -- Unpivot: one approach per column; repeat this block for each column
    -- or use a stored procedure. For manual extraction, run per-column:
    SELECT "{COLUMN_NAME}" AS val
    FROM {DATABASE}.{SCHEMA}.{TABLE}
) t ON 1=1
GROUP BY cols.COLUMN_NAME, cols.DATA_TYPE;
```

**Simpler alternative — run per column:**

```sql
-- Replace {COL} with each column name
SELECT
    COUNT_IF("{COL}" IS NULL)  AS null_count,
    COUNT(DISTINCT "{COL}")    AS distinct_count
FROM {DATABASE}.{SCHEMA}.{TABLE};
```

### 3b. Numerical columns (INTEGER, FLOAT, DECIMAL, NUMBER)

```sql
SELECT
    MIN("{COL}")    AS min_value,
    MAX("{COL}")    AS max_value,
    AVG("{COL}")    AS mean_value,
    STDDEV("{COL}") AS stddev_value
FROM {DATABASE}.{SCHEMA}.{TABLE};
```

### 3c. Datetime columns (DATE, TIMESTAMP, etc.)

```sql
SELECT
    MIN("{COL}")::VARCHAR AS min_datetime,
    MAX("{COL}")::VARCHAR AS max_datetime
FROM {DATABASE}.{SCHEMA}.{TABLE};
```

### 3d. Low-cardinality columns (distinct count <= 500)

```sql
SELECT
    "{COL}"::VARCHAR AS category,
    COUNT(*)         AS freq
FROM {DATABASE}.{SCHEMA}.{TABLE}
WHERE "{COL}" IS NOT NULL
GROUP BY "{COL}"
ORDER BY freq DESC
LIMIT 20;
```

---

## Query 4: JSON/VARIANT Schema Discovery (Optional)

Only needed for columns with data type VARIANT, OBJECT, or ARRAY that have
more than 50 distinct values. Skip if your tables have no semi-structured
columns.

### 4a. Discover key paths

Download as `json_schema_{TABLE}_{COL}.csv`.

```sql
SELECT
    f.path::VARCHAR                    AS key_path,
    TYPEOF(f.value)                    AS value_type,
    COUNT(*)                           AS occurrence_count,
    COUNT(DISTINCT f.value::VARCHAR)   AS distinct_values
FROM {DATABASE}.{SCHEMA}.{TABLE},
     LATERAL FLATTEN(input => "{COL}", recursive => true) f
WHERE NOT IS_OBJECT(f.value)
  AND NOT IS_ARRAY(f.value)
GROUP BY f.path, TYPEOF(f.value)
ORDER BY occurrence_count DESC
LIMIT 200;
```

### 4b. Top values for low-cardinality key paths

Run for each `{KEY_PATH}` from 4a where `distinct_values <= 500`.

```sql
SELECT
    GET_PATH("{COL}", '{KEY_PATH}')::VARCHAR AS val,
    COUNT(*)                                 AS freq
FROM {DATABASE}.{SCHEMA}.{TABLE}
WHERE GET_PATH("{COL}", '{KEY_PATH}') IS NOT NULL
GROUP BY val
ORDER BY freq DESC
LIMIT 20;
```

---

## File Naming Convention

After downloading, organize your files in a single directory:

```
snowflake_export/
├── ORDERS.csv              # row sample (Query 2)
├── CUSTOMERS.csv           # row sample (Query 2)
├── LINE_ITEMS.csv          # row sample (Query 2)
├── schema_ORDERS.csv       # schema metadata (Query 1)
├── schema_CUSTOMERS.csv    # schema metadata (Query 1)
├── schema_LINE_ITEMS.csv   # schema metadata (Query 1)
└── (optional profile/json_schema CSVs)
```

Then run the import script:

```bash
python backend/scripts/import_csv_to_sqlite.py \
    --csv-dir snowflake_export/ \
    --db-path snowflake_export/local.db \
    --schema-pattern "schema_*.csv"
```
