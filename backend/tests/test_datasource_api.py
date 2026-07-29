"""Saved data sources: CRUD, secrecy, connection ops, synthesis integration."""

from __future__ import annotations

import sqlite3
import time

import pytest


@pytest.fixture()
def client(isolated_client):
    return isolated_client


@pytest.fixture()
def source_db(tmp_path) -> str:
    """A real little SQLite source database."""
    path = str(tmp_path / "src.db")
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE users (user_id INTEGER PRIMARY KEY, email TEXT, country TEXT);
    """)
    conn.executemany(
        "INSERT INTO users VALUES (?,?,?)",
        [(i, f"u{i}@x.com", "US" if i % 3 else "DE") for i in range(1, 301)],
    )
    conn.commit()
    conn.close()
    return path


def _sqlite_source_body(db_path: str, name: str = "local-test") -> dict:
    return {
        "name": name,
        "connector_type": "sqlite",
        "config": {"connector_type": "sqlite", "db_path": db_path},
        "database": "main",
        "schema_name": "main",
    }


class TestDataSourceCrud:
    def test_create_list_delete_round_trip(self, client, source_db):
        resp = client.post("/api/datasources", json=_sqlite_source_body(source_db))
        assert resp.status_code == 201, resp.text
        created = resp.json()
        assert created["name"] == "local-test"
        assert created["config_summary"] == source_db

        listed = client.get("/api/datasources").json()
        assert any(s["id"] == created["id"] for s in listed)

        assert client.delete(f"/api/datasources/{created['id']}").status_code == 200
        assert client.get("/api/datasources").json() == []

    def test_duplicate_name_409(self, client, source_db):
        client.post("/api/datasources", json=_sqlite_source_body(source_db))
        resp = client.post("/api/datasources", json=_sqlite_source_body(source_db))
        assert resp.status_code == 409

    def test_unknown_id_404s(self, client):
        assert client.delete("/api/datasources/nope").status_code == 404
        assert client.post("/api/datasources/nope/test").status_code == 404
        assert client.post("/api/datasources/nope/introspect").status_code == 404

    def test_malformed_config_rejected(self, client):
        resp = client.post(
            "/api/datasources",
            json={
                "name": "bad",
                "connector_type": "sqlite",
                "config": {"nope": True},  # missing db_path
            },
        )
        assert resp.status_code == 422


class TestSecrecy:
    def test_password_never_leaves_the_server(self, client):
        secret = "hunter2-super-secret"
        resp = client.post(
            "/api/datasources",
            json={
                "name": "sf-prod",
                "connector_type": "snowflake",
                "config": {
                    "connector_type": "snowflake",
                    "account": "acct",
                    "user": "svc",
                    "password": secret,
                    "warehouse": "WH",
                },
                "database": "ANALYTICS",
                "schema_name": "PUBLIC",
            },
        )
        assert resp.status_code == 201
        assert secret not in resp.text
        assert "config" not in resp.json()

        listing = client.get("/api/datasources")
        assert secret not in listing.text
        assert all("config" not in s for s in listing.json())
        # summary identifies the connection without secrets
        assert listing.json()[0]["config_summary"] == "acct · svc · WH"


class TestConnectionOps:
    def test_test_endpoint_success_and_failure(self, client, source_db):
        ok = client.post("/api/datasources", json=_sqlite_source_body(source_db)).json()
        result = client.post(f"/api/datasources/{ok['id']}/test").json()
        assert result["success"] is True
        assert "users" in result["tables"]

        bad = client.post(
            "/api/datasources",
            json=_sqlite_source_body(
                "/nonexistent/missing.db",
                name="broken",
            ),
        ).json()
        result = client.post(f"/api/datasources/{bad['id']}/test").json()
        assert result["success"] is False
        assert result["message"]

    def test_test_endpoint_reachable_vs_unreachable(self, client, source_db):
        """POST /test — reachable → success, bad path → failure."""
        healthy = client.post(
            "/api/datasources",
            json=_sqlite_source_body(source_db, name="healthy-src"),
        ).json()
        unreachable = client.post(
            "/api/datasources",
            json=_sqlite_source_body(
                "/nonexistent/missing.db",
                name="unreachable-src",
            ),
        ).json()

        ok = client.post(f"/api/datasources/{healthy['id']}/test").json()
        assert ok["success"] is True
        assert "Connected" in ok["message"] or ok["tables"] is not None

        bad = client.post(f"/api/datasources/{unreachable['id']}/test").json()
        assert bad["success"] is False
        assert isinstance(bad["message"], str) and len(bad["message"]) > 0
        # Never leak a stack or pretend success when the file is missing
        assert bad.get("tables") in (None, [])

    def test_introspect_lists_tables(self, client, source_db):
        src = client.post("/api/datasources", json=_sqlite_source_body(source_db)).json()
        tables = client.post(f"/api/datasources/{src['id']}/introspect").json()
        assert [t["name"] for t in tables] == ["users"]

    def test_import_creates_canvas_dataset(self, client, source_db):
        src = client.post("/api/datasources", json=_sqlite_source_body(source_db)).json()
        resp = client.post(
            f"/api/datasources/{src['id']}/import",
            json={"tables": ["users"]},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["datasets_created"] == 1

        datasets = client.get("/api/datasets?limit=50").json()["items"]
        users = next(d for d in datasets if d["name"] == "users")
        assert {f["name"] for f in users["fields"]} == {"user_id", "email", "country"}
        assert users["datasource_id"] == src["id"]
        assert users["datasource_name"] == src["name"]
        assert users["datasource_connector_type"] == "sqlite"

    def test_spec_exposes_datasource_provenance_on_nodes(self, client, source_db):
        src = client.post(
            "/api/datasources",
            json=_sqlite_source_body(source_db, name="spec-src"),
        ).json()
        client.post(f"/api/datasources/{src['id']}/import", json={"tables": ["users"]})
        node = next(n for n in client.get("/spec").json()["nodes"] if n["data"]["label"] == "users")
        assert node["data"]["datasourceId"] == src["id"]
        assert node["data"]["datasourceName"] == "spec-src"
        assert node["data"]["datasourceConnectorType"] == "sqlite"

    def test_saved_source_import_tags_provenance(self, client, source_db):
        src = client.post(
            "/api/datasources",
            json=_sqlite_source_body(source_db, name="prov-src"),
        ).json()
        assert (
            client.post(
                f"/api/datasources/{src['id']}/import",
                json={"tables": ["users"]},
            ).status_code
            == 200
        )
        users = next(
            d for d in client.get("/api/datasets?limit=50").json()["items"] if d["name"] == "users"
        )
        assert users["datasource_id"] == src["id"]
        assert users["datasource_name"] == "prov-src"
        assert users["datasource_connector_type"] == "sqlite"

    def test_adhoc_import_leaves_datasource_id_null(self, client, source_db):
        resp = client.post(
            "/api/connectors/sqlite/import",
            json={
                "credentials": {"connector_type": "sqlite", "db_path": source_db},
                "tables": ["users"],
                "database": "main",
                "schema_name": "main",
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["datasets_created"] == 1
        users = next(
            d for d in client.get("/api/datasets?limit=50").json()["items"] if d["name"] == "users"
        )
        assert users["datasource_id"] is None
        assert users["datasource_name"] is None
        assert users["datasource_connector_type"] is None

    def test_same_source_reimport_still_skips(self, client, source_db):
        src = client.post(
            "/api/datasources",
            json=_sqlite_source_body(source_db, name="same-src"),
        ).json()
        first = client.post(
            f"/api/datasources/{src['id']}/import",
            json={"tables": ["users"]},
        )
        assert first.status_code == 200
        assert first.json()["datasets_created"] == 1

        second = client.post(
            f"/api/datasources/{src['id']}/import",
            json={"tables": ["users"]},
        )
        assert second.status_code == 200
        body = second.json()
        assert body["datasets_created"] == 0
        assert any("already exists" in w for w in body["warnings"])
        names = [d["name"] for d in client.get("/api/datasets?limit=50").json()["items"]]
        assert names.count("users") == 1
        assert not any(n.startswith("users (") for n in names)

    def test_cross_source_collision_disambiguates(self, client, source_db, tmp_path):
        import sqlite3

        other = str(tmp_path / "other.db")
        conn = sqlite3.connect(other)
        conn.executescript("""
            CREATE TABLE users (user_id INTEGER PRIMARY KEY, email TEXT);
            CREATE TABLE orders (order_id INTEGER PRIMARY KEY, user_id INTEGER);
        """)
        conn.commit()
        conn.close()

        src_a = client.post(
            "/api/datasources",
            json=_sqlite_source_body(source_db, name="src-a"),
        ).json()
        src_b = client.post(
            "/api/datasources",
            json=_sqlite_source_body(other, name="src-b"),
        ).json()

        first = client.post(
            f"/api/datasources/{src_a['id']}/import",
            json={"tables": ["users"]},
        )
        assert first.status_code == 200
        assert first.json()["datasets_created"] == 1

        second = client.post(
            f"/api/datasources/{src_b['id']}/import",
            json={"tables": ["users", "orders"]},
        )
        assert second.status_code == 200, second.text
        body = second.json()
        assert body["datasets_created"] == 2
        assert any(
            "Imported as 'users (sqlite)'" in w and "another source" in w for w in body["warnings"]
        )

        by_name = {d["name"]: d for d in client.get("/api/datasets?limit=50").json()["items"]}
        assert "users" in by_name
        assert by_name["users"]["datasource_id"] == src_a["id"]
        assert "users (sqlite)" in by_name
        assert by_name["users (sqlite)"]["datasource_id"] == src_b["id"]
        assert "orders" in by_name
        assert by_name["orders"]["datasource_id"] == src_b["id"]
        # Second batch should not sit on the same (0,0) grid as the first.
        assert by_name["users (sqlite)"]["position_x"] >= by_name["users"]["position_x"] + 350
        assert by_name["orders"]["position_x"] >= 350


class TestSynthesisWithDataSource:
    def test_generate_via_datasource_id_end_to_end(self, client, source_db):
        src = client.post("/api/datasources", json=_sqlite_source_body(source_db)).json()
        client.post(f"/api/datasources/{src['id']}/import", json={"tables": ["users"]})
        datasets = client.get("/api/datasets?limit=50").json()["items"]
        users = next(d for d in datasets if d["name"] == "users")

        resp = client.post(
            "/api/synthetic/generate",
            json={
                "datasource_id": src["id"],
                "tables": [{"dataset_id": users["id"], "table_name": "users"}],
                "scale": 1.0,
                "seed": 7,
            },
        )
        assert resp.status_code == 202, resp.text
        job_id = resp.json()["job_id"]

        for _ in range(60):
            status = client.get(f"/api/synthetic/jobs/{job_id}").json()
            if status["status"] in ("done", "failed"):
                break
            time.sleep(0.5)
        assert status["status"] == "done", status.get("error")
        assert status["seed"] == 7

    def test_table_missing_from_source_fails_with_clear_error(self, client, source_db, tmp_path):
        """A source whose database lacks the selected table (canvas/source
        mismatch) must fail with a message that names the table — not a
        generic 'Profile query failed.'"""
        import sqlite3 as _sqlite3

        empty_db = str(tmp_path / "empty.db")
        _sqlite3.connect(empty_db).close()

        # canvas dataset comes from source_db, but the job targets empty_db
        src_ok = client.post("/api/datasources", json=_sqlite_source_body(source_db)).json()
        client.post(f"/api/datasources/{src_ok['id']}/import", json={"tables": ["users"]})
        users = next(
            d for d in client.get("/api/datasets?limit=50").json()["items"] if d["name"] == "users"
        )
        src_empty = client.post(
            "/api/datasources",
            json=_sqlite_source_body(
                empty_db,
                name="empty-source",
            ),
        ).json()

        resp = client.post(
            "/api/synthetic/generate",
            json={
                "datasource_id": src_empty["id"],
                "tables": [{"dataset_id": users["id"], "table_name": "users"}],
            },
        )
        assert resp.status_code == 202
        job_id = resp.json()["job_id"]
        for _ in range(40):
            status = client.get(f"/api/synthetic/jobs/{job_id}").json()
            if status["status"] in ("done", "failed"):
                break
            time.sleep(0.25)
        assert status["status"] == "failed"
        assert "'users' was not found in the source database" in status["error"]

    def test_unknown_datasource_422(self, client):
        resp = client.post(
            "/api/synthetic/generate",
            json={
                "datasource_id": "datasource-missing",
                "tables": [{"dataset_id": "x", "table_name": "users"}],
            },
        )
        assert resp.status_code == 422


class TestSinkWrites:
    def _setup_source_and_dataset(self, client, source_db):
        src = client.post("/api/datasources", json=_sqlite_source_body(source_db)).json()
        client.post(f"/api/datasources/{src['id']}/import", json={"tables": ["users"]})
        users = next(
            d for d in client.get("/api/datasets?limit=50").json()["items"] if d["name"] == "users"
        )
        return src, users

    def _run_job(self, client, body) -> dict:
        resp = client.post("/api/synthetic/generate", json=body)
        assert resp.status_code == 202, resp.text
        job_id = resp.json()["job_id"]
        for _ in range(80):
            status = client.get(f"/api/synthetic/jobs/{job_id}").json()
            if status["status"] in ("done", "failed"):
                return status
            time.sleep(0.25)
        return status

    def test_sink_role_round_trip(self, client, tmp_path):
        body = _sqlite_source_body(str(tmp_path / "out.db"), name="my-sink")
        body["role"] = "sink"
        created = client.post("/api/datasources", json=body).json()
        assert created["role"] == "sink"
        listed = client.get("/api/datasources").json()
        assert listed[0]["role"] == "sink"

    def test_generate_writes_into_sqlite_sink(self, client, source_db, tmp_path):
        src, users = self._setup_source_and_dataset(client, source_db)

        sink_path = str(tmp_path / "target.db")
        sink_body = _sqlite_source_body(sink_path, name="target-sink")
        sink_body["role"] = "sink"
        sink = client.post("/api/datasources", json=sink_body).json()

        status = self._run_job(
            client,
            {
                "datasource_id": src["id"],
                "sink_id": sink["id"],
                "tables": [{"dataset_id": users["id"], "table_name": "users", "output_rows": 120}],
                "seed": 11,
            },
        )
        assert status["status"] == "done", status.get("error")
        assert status["sink_name"] == "target-sink"
        assert "wrote 1 table(s)" in status["progress_message"]

        conn = sqlite3.connect(sink_path)
        count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
        conn.close()
        assert count == 120
        assert cols == {"user_id", "email", "country"}

    def test_sink_replaces_existing_table(self, client, source_db, tmp_path):
        src, users = self._setup_source_and_dataset(client, source_db)

        sink_path = str(tmp_path / "target.db")
        stale = sqlite3.connect(sink_path)
        stale.execute("CREATE TABLE users (old_col TEXT)")
        stale.execute("INSERT INTO users VALUES ('stale')")
        stale.commit()
        stale.close()

        sink_body = _sqlite_source_body(sink_path, name="target-sink")
        sink_body["role"] = "sink"
        sink = client.post("/api/datasources", json=sink_body).json()

        status = self._run_job(
            client,
            {
                "datasource_id": src["id"],
                "sink_id": sink["id"],
                "tables": [{"dataset_id": users["id"], "table_name": "users", "output_rows": 50}],
            },
        )
        assert status["status"] == "done", status.get("error")

        conn = sqlite3.connect(sink_path)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
        count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        conn.close()
        assert "old_col" not in cols  # replaced, not appended
        assert count == 50

    def test_source_role_cannot_be_used_as_sink(self, client, source_db, tmp_path):
        src, users = self._setup_source_and_dataset(client, source_db)
        other = client.post(
            "/api/datasources",
            json=_sqlite_source_body(
                str(tmp_path / "x.db"),
                name="plain-source",
            ),
        ).json()

        resp = client.post(
            "/api/synthetic/generate",
            json={
                "datasource_id": src["id"],
                "sink_id": other["id"],
                "tables": [{"dataset_id": users["id"], "table_name": "users"}],
            },
        )
        assert resp.status_code == 422
        assert "is a source" in resp.text

    def test_sink_role_cannot_be_used_as_source(self, client, source_db, tmp_path):
        _, users = self._setup_source_and_dataset(client, source_db)
        sink_body = _sqlite_source_body(str(tmp_path / "y.db"), name="only-sink")
        sink_body["role"] = "sink"
        sink = client.post("/api/datasources", json=sink_body).json()

        resp = client.post(
            "/api/synthetic/generate",
            json={
                "datasource_id": sink["id"],
                "tables": [{"dataset_id": users["id"], "table_name": "users"}],
            },
        )
        assert resp.status_code == 422
        assert "is a sink" in resp.text
