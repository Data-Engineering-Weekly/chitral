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

### Security (local single-user)

- **No authentication** on API routes.
- Saved data sources store connector credentials **in plaintext** inside
  `synthlayer.db` (JSON `config` column). List/read responses expose only a
  non-secret `config_summary`. Do not share that DB file or expose the API
  beyond a trusted machine.

## Tests

```bash
uv run pytest -v
# Integration (Docker DBs from repo root):
#   make test-db-up && make test-postgres
```

## Layout

See [`ARCHITECTURE.md`](ARCHITECTURE.md) for modules (`app/api`, `app/connectors`,
`app/generation`, etc.).
