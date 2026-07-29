# SynthLayer backend

FastAPI application that stores the canvas semantic model (SQLite) and drives
connector introspect / import / synthetic generation.

## Requirements

- Python ≥ 3.12
- [uv](https://docs.astral.sh/uv/)

## Setup

```bash
cd backend
uv sync --extra connectors   # Snowflake, Postgres, MySQL, pandas, etc.
# or: uv sync                 # core only
```

## Run

```bash
uv run run.py
# → http://localhost:8000  (docs at /docs, health at /health)
```

On first start, `synthlayer.db` is created in this directory.

## Configuration

Optional `backend/.env` (see also root [`developers.md`](../developers.md)):

| Variable | Default | Notes |
|----------|---------|-------|
| `DATABASE_URL` | `sqlite:///./synthlayer.db` | App metadata DB |
| `CORS_ORIGINS` | localhost Vite/CRA origins | JSON array of origins |
| `OPENAI_API_KEY` | unset | Optional; LLM JSON column synthesis |
| `ARTIFACT_DIR` | system temp | Disk-backed synthesis artifacts |
| `DATASOURCE_ENCRYPTION_KEY` | unset | Fernet key for saved credentials; if unset, auto-generated at `backend/.datasource_key` |

### Security (local single-user)

- **No authentication** on API routes.
- Saved data-source credentials are Fernet-encrypted in `synthlayer.db`
  (`config` is an envelope with `_enc` / `ciphertext` / `summary`). Decrypt
  happens only server-side when connecting. Legacy plaintext rows still work.
  Pin the key with `DATASOURCE_ENCRYPTION_KEY` (or keep `.datasource_key`
  private). List/read responses expose only `config_summary`.
  If you don't set DATASOURCE_ENCRYPTION_KEY, a key is auto-generated at backend/.datasource_key. Saved datasource credentials are not portable across machines or fresh clones unless you pin that env var (or copy the key file along with the database).

## Tests

```bash
uv run pytest -v
# Integration (Docker DBs from repo root):
#   make test-db-up && make test-postgres
```

## Layout

See [`ARCHITECTURE.md`](ARCHITECTURE.md) for modules (`app/api`, `app/connectors`,
`app/generation`, etc.).
