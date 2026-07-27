#!/usr/bin/env python3
"""API-level verification for Postgres/MySQL/MongoDB connector flows."""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

API = "http://localhost:8000/api"

PG_CREDS = {
    "connector_type": "postgres",
    "host": "localhost",
    "port": 5433,
    "user": "synthlayer",
    "password": "synthlayer",
    "database": "synthlayer_test",
    "sslmode": "disable",
}

MY_CREDS = {
    "connector_type": "mysql",
    "host": "localhost",
    "port": 3307,
    "user": "synthlayer",
    "password": "synthlayer",
    "database": "synthlayer_test",
    "ssl": False,
}

MONGO_CREDS = {
    "connector_type": "mongodb",
    "uri": os.environ.get(
        "TEST_MONGODB_URL",
        "mongodb://synthlayer:synthlayer@localhost:27018/?authSource=admin",
    ),
}
MONGO_DATABASE = "synthlayer_test"
MONGO_SCHEMA = "default"


def req(method: str, path: str, body: dict | None = None) -> tuple[int, object]:
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(
        f"{API}{path}",
        data=data,
        headers={"Content-Type": "application/json"} if data else {},
        method=method,
    )
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            raw = resp.read().decode()
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = raw
        return e.code, payload


def cleanup_users_orders() -> None:
    status, body = req("GET", "/datasets?limit=10000")
    items = body["items"] if isinstance(body, dict) else body
    targets = [d for d in items if d["name"] in ("users", "orders")]
    ids = {d["id"] for d in targets}

    _, rels = req("GET", "/relationships")
    for rel in rels:
        if rel["source_id"] in ids or rel["target_id"] in ids:
            req("DELETE", f"/relationships/{rel['id']}")

    for d in targets:
        req("DELETE", f"/datasets/{d['id']}")


def verify_connector(
    name: str,
    connector: str,
    creds: dict,
    schema: str,
    *,
    database: str | None = None,
    expect_relationships: int = 1,
) -> bool:
    print(f"\n=== {name} ===")
    ok = True
    database = database or creds.get("database", "")

    def check(label: str, passed: bool, detail: str = "") -> None:
        nonlocal ok
        mark = "PASS" if passed else "FAIL"
        print(f"  [{mark}] {label}" + (f" — {detail}" if detail else ""))
        ok = ok and passed

    cleanup_users_orders()

    status, body = req("POST", f"/connectors/{connector}/test", creds)
    check("Test connection", status == 200 and body.get("success"), str(body))

    status, body = req(
        "POST",
        f"/connectors/{connector}/introspect",
        {"credentials": creds, "database": database, "schema_name": schema},
    )
    tables = {t["name"] for t in body} if status == 200 else set()
    check("Introspect", status == 200 and {"users", "orders"} <= tables, str(sorted(tables)))

    status, body = req(
        "POST",
        f"/connectors/{connector}/infer-relationships",
        {
            "credentials": creds,
            "database": database,
            "schema_name": schema,
            "table_names": ["users", "orders"],
        },
    )
    rels = body.get("relationships", []) if status == 200 else []
    if expect_relationships == 0:
        check("Infer relationships", status == 200 and len(rels) == 0, f"{len(rels)} inferred")
    else:
        check("Infer relationships", status == 200 and len(rels) >= 1, f"{len(rels)} inferred")

    status, body = req(
        "POST",
        f"/connectors/{connector}/import",
        {
            "credentials": creds,
            "database": database,
            "schema_name": schema,
            "tables": ["users", "orders"],
            "infer_relationships": True,
        },
    )
    check(
        "Import",
        status == 200
        and body.get("datasets_created") == 2
        and body.get("relationships_created") == expect_relationships,
        str(body),
    )

    source_name = f"verify-{connector}-{int(time.time())}"
    status, body = req(
        "POST",
        "/datasources",
        {
            "name": source_name,
            "connector_type": connector,
            "config": creds,
            "database": database,
            "schema_name": schema,
        },
    )
    source_id = body.get("id") if status == 201 else None
    check("Save data source", status == 201, source_id or str(body))

    _, datasets = req("GET", "/datasets?limit=10000")
    items = datasets["items"] if isinstance(datasets, dict) else datasets
    users = next((d for d in items if d["name"] == "users"), None)
    check("Dataset 'users' on canvas DB", users is not None)

    status, body = req(
        "POST",
        "/synthetic/generate",
        {
            "datasource_id": source_id,
            "tables": [{"dataset_id": users["id"], "table_name": "users"}],
            "scale": 0.5,
            "seed": 42,
        },
    )
    job_id = body.get("job_id") if status == 202 else None
    check("Start synthesis job", status == 202 and job_id, str(body))

    complete = False
    if job_id:
        for _ in range(60):
            time.sleep(1)
            status, body = req("GET", f"/synthetic/jobs/{job_id}")
            if status == 200 and body.get("status") == "done":
                complete = True
                break
    check("Synthesis completes", complete)

    dl_status = 0
    if complete:
        dl = urllib.request.Request(f"{API}/synthetic/jobs/{job_id}/download?format=csv")
        try:
            with urllib.request.urlopen(dl, timeout=60) as resp:
                dl_status = resp.status
                content = resp.read(200)
        except urllib.error.HTTPError as e:
            dl_status = e.code
            content = b""
        check("Download CSV", dl_status == 200 and len(content) > 0, f"status={dl_status}")

    if source_id:
        req("DELETE", f"/datasources/{source_id}")
    cleanup_users_orders()

    return ok


def main() -> int:
    try:
        urllib.request.urlopen("http://localhost:8000/health", timeout=5)
    except Exception as exc:
        print(f"Backend not reachable at :8000 — start with: cd backend && uv run run.py ({exc})")
        return 1

    pg_ok = verify_connector("PostgreSQL", "postgres", PG_CREDS, "public")
    my_ok = verify_connector("MySQL", "mysql", MY_CREDS, MY_CREDS["database"])
    mongo_ok = verify_connector(
        "MongoDB",
        "mongodb",
        MONGO_CREDS,
        MONGO_SCHEMA,
        database=MONGO_DATABASE,
        expect_relationships=0,
    )
    all_ok = pg_ok and my_ok and mongo_ok
    print(f"\nOverall: {'PASS' if all_ok else 'FAIL'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
