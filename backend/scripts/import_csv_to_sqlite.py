"""
import_csv_to_sqlite.py — Load Snowflake-exported CSVs into a local SQLite DB.

Usage:
    python backend/scripts/import_csv_to_sqlite.py \
        --csv-dir snowflake_export/ \
        --db-path snowflake_export/local.db \
        --schema-pattern "schema_*.csv"

The script:
  1. Reads every CSV in --csv-dir whose name does NOT match --schema-pattern
     and loads it as a table (filename minus .csv = table name).
  2. If --schema-pattern is given, reads matching CSVs and stores the original
     Snowflake column types in a _synthlayer_column_types metadata table.
"""
from __future__ import annotations

import argparse
import fnmatch
import logging
import sqlite3
import sys
from pathlib import Path

import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

_META_TABLE = "_synthlayer_column_types"


def _create_meta_table(conn: sqlite3.Connection) -> None:
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS {_META_TABLE} (
            table_name  TEXT NOT NULL,
            column_name TEXT NOT NULL,
            data_type   TEXT NOT NULL,
            is_nullable TEXT,
            is_primary_key TEXT,
            ordinal_position INTEGER,
            PRIMARY KEY (table_name, column_name)
        )
    """)
    conn.commit()


def _load_schema_csv(
    schema_path: Path,
    table_name: str,
    conn: sqlite3.Connection,
) -> None:
    """Parse a schema CSV (from Query 1) and insert rows into the meta table."""
    df = pd.read_csv(schema_path)

    col_map = {c.upper(): c for c in df.columns}

    col_name_key = col_map.get("COLUMN_NAME", "COLUMN_NAME")
    data_type_key = col_map.get("DATA_TYPE", "DATA_TYPE")
    nullable_key = col_map.get("IS_NULLABLE", "IS_NULLABLE")
    pk_key = col_map.get("IS_PRIMARY_KEY", "IS_PRIMARY_KEY")
    ordinal_key = col_map.get("ORDINAL_POSITION", "ORDINAL_POSITION")

    for _, row in df.iterrows():
        conn.execute(
            f"""
            INSERT OR REPLACE INTO {_META_TABLE}
                (table_name, column_name, data_type, is_nullable, is_primary_key, ordinal_position)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                table_name,
                str(row.get(col_name_key, "")),
                str(row.get(data_type_key, "TEXT")),
                str(row.get(nullable_key, "YES")),
                str(row.get(pk_key, "FALSE")),
                int(row.get(ordinal_key, 0)) if pd.notna(row.get(ordinal_key)) else 0,
            ),
        )
    conn.commit()
    logger.info("  Loaded schema metadata for '%s' (%d columns)", table_name, len(df))


def _load_data_csv(csv_path: Path, table_name: str, conn: sqlite3.Connection) -> None:
    """Read a data CSV and load it into a SQLite table."""
    df = pd.read_csv(csv_path, low_memory=False)
    if df.empty:
        logger.warning("  Skipping '%s' — CSV is empty", table_name)
        return

    df.to_sql(table_name, conn, if_exists="replace", index=False)
    logger.info("  Loaded %d rows into '%s' (%d columns)", len(df), table_name, len(df.columns))


def _infer_table_name_from_schema_file(filename: str, schema_pattern: str) -> str:
    """
    Extract the table name from a schema filename.
    e.g. schema_pattern="schema_*.csv", filename="schema_ORDERS.csv" → "ORDERS"
    """
    prefix = schema_pattern.split("*")[0]
    suffix = schema_pattern.split("*")[1] if "*" in schema_pattern else ".csv"
    name = filename
    if name.startswith(prefix):
        name = name[len(prefix):]
    if name.endswith(suffix):
        name = name[: -len(suffix)]
    return name


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Import Snowflake-exported CSVs into a local SQLite database."
    )
    parser.add_argument(
        "--csv-dir",
        required=True,
        help="Directory containing CSV files to import.",
    )
    parser.add_argument(
        "--db-path",
        required=True,
        help="Path to the target SQLite database file (created if it doesn't exist).",
    )
    parser.add_argument(
        "--schema-pattern",
        default="schema_*.csv",
        help="Glob pattern for schema metadata CSVs (default: 'schema_*.csv').",
    )
    args = parser.parse_args()

    csv_dir = Path(args.csv_dir)
    if not csv_dir.is_dir():
        logger.error("CSV directory does not exist: %s", csv_dir)
        sys.exit(1)

    db_path = Path(args.db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(db_path))
    logger.info("Opened SQLite database: %s", db_path)

    _create_meta_table(conn)

    all_csvs = sorted(csv_dir.glob("*.csv"))
    schema_files: list[Path] = []
    data_files: list[Path] = []

    for csv_path in all_csvs:
        if fnmatch.fnmatch(csv_path.name, args.schema_pattern):
            schema_files.append(csv_path)
        elif not csv_path.name.startswith(("profile_", "json_schema_")):
            data_files.append(csv_path)

    # Load schema metadata first
    if schema_files:
        logger.info("Loading schema metadata from %d file(s)...", len(schema_files))
        for sf in schema_files:
            table_name = _infer_table_name_from_schema_file(sf.name, args.schema_pattern)
            _load_schema_csv(sf, table_name, conn)

    # Load data CSVs
    logger.info("Loading data from %d CSV file(s)...", len(data_files))
    for df_path in data_files:
        table_name = df_path.stem  # filename without .csv
        _load_data_csv(df_path, table_name, conn)

    conn.close()
    logger.info("Done. SQLite database ready at: %s", db_path)


if __name__ == "__main__":
    main()
