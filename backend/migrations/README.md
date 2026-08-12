# Metadata migrations

Alembic owns metadata-schema changes from revision `0001_current_schema` onward.
Current head is `0002_generation_specs`, which additively creates the mutable
draft identity and append-only published-version tables.

```bash
cd backend
uv run alembic upgrade head
uv run alembic current
```

`app.core.database.init_db()` performs the same upgrade at application start. A
pre-Alembic database is adopted once: missing legacy additive columns/tables are
created without replacing existing rows, the database is stamped at the current
baseline, and normal Alembic upgrades continue from there. Legacy adoption
creates baseline tables only; later tables are always created by their Alembic
revision.

New changes must add a reviewed revision. Do not edit a released revision or use
`Base.metadata.create_all()` as a replacement for a migration.

`alembic downgrade base` drops all managed baseline tables. It is tested only
against disposable databases and must never be used to roll back a populated
environment. Application rollback keeps additive schema in place and deploys a
compatible older reader.

For a disposable Phase 1 rollback test, downgrade only to
`0001_current_schema`; this removes `generation_spec_versions` and
`generation_specs` while preserving all baseline semantic tables and rows.
Production rollback should disable `GENERATION_SPECS_ENABLED` and leave the
additive tables in place so a later redeploy can read existing versions.
