"""
MongoDBConnector — read-only introspection via pymongo.

Collections map to tables. Schema is a fixed sentinel ("default") because
MongoDB has no schema namespace. Field metadata is inferred from sampled
documents (no fixed collection schema).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from app.connectors.base import BaseConnector, ConnectorError, FieldInfo, TableInfo

DEFAULT_SCHEMA = "default"
_SCHEMA_SAMPLE_SIZE = 100

_SYSTEM_DATABASES = frozenset(
    {
        "admin",
        "local",
        "config",
    }
)


def resolve_mongodb_schema(schema_name: str | None = None) -> str:
    """MongoDB has no schemas — always return the fixed sentinel."""
    return schema_name or DEFAULT_SCHEMA


def map_bson_type(value: Any) -> str:
    """Map a Python/BSON runtime value to a SynthLayer canonical type."""
    if value is None:
        return "VARCHAR"
    type_name = type(value).__name__
    if type_name == "ObjectId":
        return "VARCHAR"
    if isinstance(value, bool):
        return "BOOLEAN"
    if isinstance(value, int) and not isinstance(value, bool):
        return "INTEGER"
    if isinstance(value, float):
        return "FLOAT"
    if isinstance(value, datetime):
        return "TIMESTAMP"
    if isinstance(value, date):
        return "DATE"
    # Nested documents / arrays — include Mapping/Sequence wrappers (e.g.
    # bson.SON, UserDict) that are not plain dict/list subclasses.
    if isinstance(value, Mapping) or (
        isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))
    ):
        return "JSON"
    if isinstance(value, (bytes, bytearray)):
        return "BINARY"
    if isinstance(value, str):
        return "VARCHAR"
    if type_name == "Decimal128":
        return "DECIMAL"
    if type_name == "Binary":
        return "BINARY"
    return "VARCHAR"


def _merge_types(types: set[str]) -> str:
    """Collapse observed types for one field into a single canonical type."""
    types = {t for t in types if t}
    if not types:
        return "VARCHAR"
    if len(types) == 1:
        return next(iter(types))
    if types <= {"INTEGER", "FLOAT", "DECIMAL"}:
        if "FLOAT" in types:
            return "FLOAT"
        if "DECIMAL" in types:
            return "DECIMAL"
        return "INTEGER"
    if types <= {"DATE", "TIMESTAMP"}:
        return "TIMESTAMP"
    if "JSON" in types:
        return "JSON"
    return "VARCHAR"


@dataclass
class MongoDBConfig:
    """Mongo Dbconfig."""

    uri: str

    def connect(self, *, server_selection_timeout_ms: int = 10_000) -> Any:
        """Open a pymongo MongoClient. All MongoDB classes use this."""
        try:
            from pymongo import MongoClient
        except ImportError as exc:
            raise ConnectorError(
                "MongoDB driver is not installed. Run: uv sync",
                str(exc),
            ) from exc

        try:
            client = MongoClient(
                self.uri,
                serverSelectionTimeoutMS=server_selection_timeout_ms,
            )
            # Force early failure on bad URI / network / auth.
            client.admin.command("ping")
            return client
        except ConnectorError:
            raise
        except Exception as exc:
            raise ConnectorError(
                "Could not connect to MongoDB.",
                str(exc),
            ) from exc


class MongoDBConnector(BaseConnector):
    """Read-only MongoDB connector using sample-based schema inference."""

    def __init__(self, config: MongoDBConfig) -> None:
        self._config = config

    def _get_client(self) -> Any:
        return self._config.connect()

    def test_connection(self) -> bool:
        """Test test connection.

        Returns:
            bool.
        """
        client = self._get_client()
        try:
            client.admin.command("ping")
            return True
        finally:
            client.close()

    def list_databases(self) -> list[str]:
        """List list databases.

        Returns:
            list[str].
        """
        client = self._get_client()
        try:
            names = client.list_database_names()
            return sorted(n for n in names if n not in _SYSTEM_DATABASES)
        except Exception as exc:
            raise ConnectorError(
                "Failed to list MongoDB databases.",
                str(exc),
            ) from exc
        finally:
            client.close()

    def list_schemas(self, database: str) -> list[str]:
        """List list schemas.

        Args:
            database: str.

        Returns:
            list[str].
        """
        return [DEFAULT_SCHEMA]

    def list_tables(self, database: str, schema: str) -> list[TableInfo]:
        """List list tables.

        Args:
            database: str.
            schema: str.

        Returns:
            list[TableInfo].
        """
        schema = resolve_mongodb_schema(schema)
        client = self._get_client()
        try:
            # Mongo creates databases lazily on first write — do not require
            # the name to appear in list_database_names() or empty / newly
            # typed DB names become unbrowsable after a successful Test.
            db = client[database]
            try:
                names = sorted(db.list_collection_names())
            except Exception as exc:
                raise ConnectorError(
                    f"Failed to list collections in database '{database}'.",
                    str(exc),
                ) from exc

            tables: list[TableInfo] = []
            for name in names:
                row_count: int | None
                try:
                    row_count = int(db[name].estimated_document_count())
                except Exception:
                    row_count = None
                tables.append(
                    TableInfo(
                        name=name,
                        schema=schema,
                        database=database,
                        row_count=row_count,
                        comment=None,
                    ),
                )
            return tables
        finally:
            client.close()

    def describe_table(
        self,
        database: str,
        schema: str,
        table: str,
    ) -> list[FieldInfo]:
        """Handle describe table.

        Args:
            database: str.
            schema: str.
            table: str.

        Returns:
            list[FieldInfo].
        """
        schema = resolve_mongodb_schema(schema)
        client = self._get_client()
        try:
            db = client[database]
            if table not in db.list_collection_names():
                raise ConnectorError(
                    f"Collection '{table}' not found in {database}.{schema}.",
                    "list_collection_names did not include the collection.",
                )

            coll = db[table]
            docs = self._sample_documents(coll, table)

            if not docs:
                return [
                    FieldInfo(
                        name="_id",
                        data_type="VARCHAR",
                        is_nullable=False,
                        is_primary_key=True,
                        is_unique=True,
                        comment="Inferred from empty collection",
                    ),
                ]

            field_types: dict[str, set[str]] = {}
            field_null_seen: dict[str, bool] = {}
            field_present: Counter[str] = Counter()

            for doc in docs:
                if not isinstance(doc, dict):
                    continue
                keys = set(doc.keys())
                for key in keys:
                    field_present[key] += 1
                    value = doc[key]
                    if value is None:
                        field_null_seen[key] = True
                        field_types.setdefault(key, set())
                    else:
                        field_types.setdefault(key, set()).add(map_bson_type(value))
                        field_null_seen.setdefault(key, False)
                for key in field_types:
                    if key not in keys:
                        field_null_seen[key] = True

            ordered_keys = sorted(field_types.keys(), key=lambda k: (k != "_id", k))
            sample_count = len(docs)
            fields: list[FieldInfo] = []
            for key in ordered_keys:
                is_id = key == "_id"
                present = field_present.get(key, 0)
                is_nullable = (not is_id) and (
                    field_null_seen.get(key, False) or present < sample_count
                )
                fields.append(
                    FieldInfo(
                        name=key,
                        data_type=_merge_types(field_types[key]),
                        is_nullable=is_nullable,
                        is_primary_key=is_id,
                        is_unique=is_id,
                        comment=f"Inferred from {sample_count} sampled document(s)",
                    ),
                )
            return fields
        finally:
            client.close()

    def _sample_documents(self, coll: Any, table: str) -> list[dict]:
        try:
            docs = list(
                coll.aggregate(
                    [
                        {"$sample": {"size": _SCHEMA_SAMPLE_SIZE}},
                    ]
                )
            )
        except Exception:
            try:
                docs = list(coll.find().limit(_SCHEMA_SAMPLE_SIZE))
            except Exception as exc:
                raise ConnectorError(
                    f"Failed to sample collection '{table}' for schema inference.",
                    str(exc),
                ) from exc
        return [d for d in docs if isinstance(d, dict)]
