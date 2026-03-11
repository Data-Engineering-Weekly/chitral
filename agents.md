# Agent Instructions

Guidelines for AI agents working on this codebase.

---

## Backend

### Running the Backend

```bash
cd backend
source .venv/bin/activate
uv run run.py
```

### Running Unit Tests

Always activate the virtual environment and use `uv` to run tests:

```bash
cd backend
source .venv/bin/activate
uv run pytest
```

With verbose output:

```bash
cd backend
source .venv/bin/activate
uv run pytest -v
```

Run a specific test file:

```bash
cd backend
source .venv/bin/activate
uv run pytest tests/synthetic/test_sqlite_profiler.py -v
```

### Installing Dependencies

```bash
cd backend
uv sync                     # core dependencies only
uv sync --extra connectors  # includes Snowflake, SDV, pandas
```

**Do not** use `pip install` or `python -m pytest` directly. Always use `uv run`.

---

## Frontend

```bash
cd frontend
npm install
npm run dev
```

---

## Key Conventions

- Backend virtual environment lives at `backend/.venv`
- Python version: >= 3.12
- Test framework: pytest (configured in `backend/pyproject.toml`)
- `pythonpath` is set to `"."` in pytest config, so imports use `app.*` and `tests.*`
