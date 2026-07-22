# SynthLayer

SynthLayer is a **local semantic-layer + synthetic-data** workbench: connect a database, import tables onto a canvas, design relationships, and generate privacy-preserving synthetic data from statistical profiles.

> **Security posture — read this first**
>
> SynthLayer is a **local, single-user developer tool**. There is **no authentication**.
> The API trusts whoever can reach it. Do **not** expose the backend to the public
> internet without putting it behind your own auth/gateway.
>
> Saved data-source credentials (passwords, connection URIs) are stored **in
> plaintext** in the local app database (`backend/synthlayer.db`). They are never
> returned by list/read APIs, but anyone with filesystem access to that DB file
> can read them. Treat the machine as a trusted workstation.

---

## Prerequisites

| Tool | Version |
|------|---------|
| [Python](https://www.python.org/) | ≥ 3.12 |
| [uv](https://docs.astral.sh/uv/) | latest |
| [Node.js](https://nodejs.org/) | ≥ 18 |
| [npm](https://www.npmjs.com/) | ≥ 9 |
| [Docker](https://www.docker.com/) (optional) | for connector integration-test DBs |

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

---

## Quick start

```bash
# Install dependencies
make install
# equivalent to:
#   cd backend && uv sync --extra connectors
#   cd frontend && npm ci

# Terminal 1 — API (http://localhost:8000)
cd backend
uv run run.py

# Terminal 2 — UI (http://localhost:5173)
cd frontend
npm run dev
```

Open **http://localhost:5173**. Interactive API docs: **http://localhost:8000/docs**.

| Service | Default URL |
|---------|-------------|
| Frontend (Vite) | http://localhost:5173 |
| Backend API | http://localhost:8000 |
| Health check | http://localhost:8000/health |

---

## Connector support

| Connector | Source (profile / import) | Sink (write synthetic tables) | Automated tests |
|-----------|---------------------------|-------------------------------|-----------------|
| **SQLite** | Supported | Supported | Strong unit tests |
| **Snowflake** | Supported | Supported (batched INSERT; no staged COPY yet) | Unit / mocked only — **no live integration suite in CI** |
| **PostgreSQL** | Supported | **Not yet** (download-only; 422 if selected as sink) | Unit + Docker integration |
| **MySQL** | Supported | **Not yet** | Unit + Docker integration |
| **MongoDB** | Supported (collections; no FK inference) | **Not yet** | Unit + Docker integration |

Empty tables/collections can be imported but **generation requires ≥ 1 source row**.

### Integration-test databases

```bash
make test-db-up          # Postgres :5433, MySQL :3307, MongoDB :27018
python scripts/seed_e2e_dbs.py
make test-postgres       # or test-mysql / test-mongodb
make test-db-down
```

Default URLs (also in `.env.test.example`):

- `postgresql://synthlayer:synthlayer@localhost:5433/synthlayer_test`
- `mysql://synthlayer:synthlayer@localhost:3307/synthlayer_test`
- `mongodb://synthlayer:synthlayer@localhost:27018/?authSource=admin`

Without these env vars, `make test` skips ~88 integration tests on purpose.

---

## CORS (local by default)

By default the API allows only localhost frontends:

- `http://localhost:5173` / `http://127.0.0.1:5173`
- `http://localhost:3000` / `http://127.0.0.1:3000`

To allow other origins, set in `backend/.env`:

```env
CORS_ORIGINS=["http://localhost:5173","https://your-frontend.example"]
```

Do **not** set `["*"]` on a networked deployment without auth.

---

## Common commands

| Command | Purpose |
|---------|---------|
| `make install` | Backend + frontend deps |
| `make test` | Backend unit tests (`uv run pytest`) |
| `make lint` | Frontend ESLint |
| `make build` | Frontend production build |
| `make test:e2e` | Playwright browser tests |
| `make test-db-up` | Start Docker test DBs |

More detail: [`developers.md`](developers.md), [`AGENTS.md`](AGENTS.md), [`backend/ARCHITECTURE.md`](backend/ARCHITECTURE.md).

---

## License

[MIT](LICENSE)
