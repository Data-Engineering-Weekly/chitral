# SynthLayer Developer Guide

This guide covers everything you need to run and deploy the SynthLayer platform locally and in production.

---

## Table of Contents

- [Repository Structure](#repository-structure)
- [Prerequisites](#prerequisites)
- [Backend](#backend)
  - [Local Setup](#backend-local-setup)
  - [Running in Development](#running-the-backend-in-development)
  - [Configuration](#backend-configuration)
  - [API Documentation](#api-documentation)
  - [Running Tests](#running-backend-tests)
  - [Deploying to Production](#deploying-the-backend)
- [Frontend](#frontend)
  - [Local Setup](#frontend-local-setup)
  - [Running in Development](#running-the-frontend-in-development)
  - [Building for Production](#building-the-frontend)
  - [Deploying to Production](#deploying-the-frontend)
- [Running Both Together](#running-both-together)
- [Environment Variables Reference](#environment-variables-reference)

---

## Repository Structure

```
synthlayer/
├── backend/         # FastAPI backend (Python, SQLite, uv)
├── frontend/        # React + Vite + TypeScript frontend
└── spec/            # OpenSemantics Interface (OSI) spec files
```

---

## Prerequisites

| Tool | Version | Purpose |
|------|---------|---------|
| [Python](https://python.org) | ≥ 3.12 | Backend runtime |
| [uv](https://docs.astral.sh/uv/) | latest | Python package & project manager |
| [Node.js](https://nodejs.org) | ≥ 18 | Frontend runtime |
| [npm](https://npmjs.com) | ≥ 9 | Frontend package manager |

Install `uv` (if not already installed):

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

---

## Backend

The backend is a **FastAPI** application with a **SQLite** database, managed with **uv**.

### Backend Local Setup

```bash
cd backend

# Install all dependencies (including optional connectors)
uv sync --extra connectors

# Or, for core dependencies only (no Snowflake connector):
uv sync
```

This creates a `.venv` virtual environment automatically.

### Running the Backend in Development

```bash
cd backend
uv run run.py
```

The server starts at **http://localhost:8000** with hot-reload enabled.

> **Note:** On first run, `synthlayer.db` (SQLite) is created automatically in the `backend/` directory.

#### Optional: Run with Uvicorn directly

```bash
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

#### Database Migration (YAML → SQLite)

If you have an existing `spec.yaml` and need to migrate it into the database:

```bash
cd backend
uv run scripts/migrate.py
```

### Backend Configuration

Create a `.env` file in the `backend/` directory to override defaults:

```env
# backend/.env

DATABASE_URL=sqlite:///./synthlayer.db
API_PREFIX=/api
APP_NAME=SynthLayer
APP_VERSION=0.1.0
# Localhost frontends only by default. JSON array. Do not use ["*"] without auth.
CORS_ORIGINS=["http://localhost:5173","http://127.0.0.1:5173","http://localhost:3000","http://127.0.0.1:3000"]
```

> **Security:** SynthLayer has **no API authentication**. Saved data-source
> passwords are stored **in plaintext** in `synthlayer.db`. Use only on a
> trusted local machine. See the root [README](README.md) security section.

For a Snowflake-connected workflow, add your Snowflake credentials:

```env
SNOWFLAKE_ACCOUNT=your_account
SNOWFLAKE_USER=your_user
SNOWFLAKE_PASSWORD=your_password
SNOWFLAKE_WAREHOUSE=your_warehouse
SNOWFLAKE_DATABASE=your_database
SNOWFLAKE_SCHEMA=your_schema
```

### API Documentation

Once the backend is running, interactive docs are available at:

| Interface | URL |
|-----------|-----|
| Swagger UI | http://localhost:8000/docs |
| ReDoc | http://localhost:8000/redoc |
| Health Check | http://localhost:8000/health |
| OSI YAML Export | http://localhost:8000/api/export/osi |

### Running Backend Tests

```bash
cd backend
uv run pytest
```

To run with verbose output:

```bash
uv run pytest -v
```

### Deploying the Backend

#### Option 1: Run Directly on a Server

```bash
# On the remote server
cd backend
uv sync --extra connectors
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 4
```

Use a process manager like [systemd](https://systemd.io/) or [supervisord](http://supervisord.org/) to keep the process running.

#### Option 2: Docker

Create a `Dockerfile` in `backend/`:

```dockerfile
FROM python:3.12-slim

WORKDIR /app

# Install uv
RUN pip install uv

# Copy project files
COPY pyproject.toml uv.lock ./
RUN uv sync --extra connectors --no-dev

COPY . .

EXPOSE 8000
CMD ["uv", "run", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "4"]
```

Build and run:

```bash
docker build -t synthlayer-backend ./backend
docker run -p 8000:8000 --env-file backend/.env synthlayer-backend
```

#### Option 3: Cloud (e.g., Railway, Render, Fly.io)

Point the platform to the `backend/` directory and set the start command:

```
uv sync --extra connectors && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Set all required environment variables in the platform's dashboard.

> **Note on SQLite in production:** SQLite is fine for small deployments. For concurrent multi-user production workloads, consider migrating to PostgreSQL by updating `DATABASE_URL` to a Postgres connection string. No other code changes are required — SQLAlchemy handles the rest.

---

## Frontend

The frontend is a **React 19** application built with **Vite**, **TypeScript**, and **Tailwind CSS v4**.

### Frontend Local Setup

```bash
cd frontend
npm install
```

### Running the Frontend in Development

```bash
cd frontend
npm run dev
```

The app starts at **http://localhost:5173** by default. It expects the backend API to be running at `http://localhost:8000`.

### Linting

```bash
cd frontend
npm run lint
```

### Building the Frontend

Compile TypeScript and bundle for production:

```bash
cd frontend
npm run build
```

Output is written to `frontend/dist/`. Preview the production build locally:

```bash
npm run preview
```

### Deploying the Frontend

#### Option 1: Static Hosting (Netlify, Vercel, GitHub Pages)

1. Build the project:
   ```bash
   cd frontend && npm run build
   ```
2. Deploy the `frontend/dist/` directory to your static host.
3. Set the environment variable `VITE_API_URL` (if used) to point at your deployed backend URL.

For Vercel, add a `vercel.json` at the repo root to handle SPA routing:

```json
{
  "rewrites": [{ "source": "/(.*)", "destination": "/index.html" }]
}
```

#### Option 2: Docker / Nginx

```dockerfile
# frontend/Dockerfile
FROM node:20-alpine AS builder
WORKDIR /app
COPY package*.json ./
RUN npm ci
COPY . .
RUN npm run build

FROM nginx:alpine
COPY --from=builder /app/dist /usr/share/nginx/html
EXPOSE 80
```

Build and run:

```bash
docker build -t synthlayer-frontend ./frontend
docker run -p 80:80 synthlayer-frontend
```

#### Option 3: Cloud (Railway, Render)

Set the build command and publish directory:

| Setting | Value |
|---------|-------|
| Build command | `npm run build` |
| Publish directory | `dist` |

---

## Running Both Together

For local full-stack development, run the backend and frontend in separate terminals:

**Terminal 1 — Backend:**
```bash
cd backend && uv run run.py
```

**Terminal 2 — Frontend:**
```bash
cd frontend && npm run dev
```

The frontend dev server proxies API calls to the backend automatically via the Vite config.

---

## Environment Variables Reference

### Backend (`backend/.env`)

| Variable | Default | Description |
|----------|---------|-------------|
| `DATABASE_URL` | `sqlite:///./synthlayer.db` | SQLAlchemy database URL |
| `API_PREFIX` | `/api` | URL prefix for all API routes |
| `APP_NAME` | `SynthLayer` | App name shown in docs |
| `APP_VERSION` | `0.1.0` | App version shown in docs |
| `CORS_ORIGINS` | localhost Vite/CRA origins (JSON array) | Allowed browser origins. Override for other hosts; never use `["*"]` without auth. |
| `SNOWFLAKE_ACCOUNT` | — | Snowflake account identifier |
| `SNOWFLAKE_USER` | — | Snowflake username |
| `SNOWFLAKE_PASSWORD` | — | Snowflake password |
| `SNOWFLAKE_WAREHOUSE` | — | Snowflake warehouse name |
| `SNOWFLAKE_DATABASE` | — | Snowflake database name |
| `SNOWFLAKE_SCHEMA` | — | Snowflake schema name |

### Frontend (`frontend/.env`)

| Variable | Default | Description |
|----------|---------|-------------|
| `VITE_API_URL` | `http://localhost:8000` | Base URL for the backend API |
