# SynthLayer – Phase 1 Specification

## Overview

**SynthLayer** is a visual semantic layer designer. It lets data teams define and manage datasets, fields, relationships, and metrics as a graph — then exports that graph as a portable, OSI-compliant YAML spec.

Phase 1 delivers the foundational canvas UI and a persisted REST backend. No auth, no multi-tenancy, no collaboration — single-user local tool.

---

## Goals

| Goal | Description |
|------|-------------|
| Visual graph editor | Create, connect, and arrange dataset and metric nodes on a canvas |
| Persistent state | All graph data survives page reload via SQLite backend |
| REST API | Full CRUD for datasets, fields, metrics, and relationships |
| OSI export | Export the semantic graph as a clean, portable YAML spec |
| Metadata editing | Enrich datasets and fields with type, owner, description, AI synonyms, and instructions |

## Non-Goals (Phase 1)

- Authentication / multi-user support
- Git-backed version history
- Real database connectivity or query execution
- AI-assisted suggestions
- Organization or project namespacing

---

## Core Entities

### Dataset
Represents a table or view in a data warehouse.

| Field | Type | Notes |
|-------|------|-------|
| `id` | `string` (UUID) | Auto-generated |
| `name` | `string` | Display label (e.g. `fct_orders`) |
| `type` | `enum` | `dimension`, `fact`, `view` |
| `description` | `string` | Human-readable description |
| `owner` | `string` | Team or person (e.g. `data-team`) |
| `ai_instructions` | `string` | Context for AI query tools |
| `ai_synonyms` | `string[]` | Alternate names for search/AI |
| `position_x` | `float` | Canvas X position |
| `position_y` | `float` | Canvas Y position |
| `fields` | `Field[]` | Ordered list of columns |

### Field
A column within a dataset.

| Field | Type | Notes |
|-------|------|-------|
| `id` | `string` (UUID) | Auto-generated |
| `dataset_id` | `string` | FK to parent dataset |
| `name` | `string` | Column name |
| `data_type` | `string` | e.g. `UUID`, `VARCHAR`, `DECIMAL(10,2)`, `TIMESTAMP` |
| `is_primary_key` | `bool` | Whether this field is a PK |
| `ai_synonyms` | `string[]` | Alternate names for search/AI |
| `position` | `int` | Display order |

### Metric
A calculated measure derived from one or more datasets.

| Field | Type | Notes |
|-------|------|-------|
| `id` | `string` (UUID) | Auto-generated |
| `name` | `string` | Display label (e.g. `Gross Merchandise Value`) |
| `description` | `string` | What this metric represents |
| `formula` | `string` | SQL-like expression (e.g. `SUM(amount)`) |
| `position_x` | `float` | Canvas X position |
| `position_y` | `float` | Canvas Y position |

### Relationship
A directed edge connecting two nodes (dataset-to-dataset or dataset-to-metric).

| Field | Type | Notes |
|-------|------|-------|
| `id` | `string` | Edge ID (e.g. `e-users-orders`) |
| `source_id` | `string` | Source node ID |
| `target_id` | `string` | Target node ID |
| `source_handle` | `string` | e.g. `col-user_id-source` |
| `target_handle` | `string` | e.g. `col-user_id-target` |
| `relationship_type` | `enum` | `one_to_many` (default) |

---

## REST API

Base URL: `http://localhost:8000`  
API prefix: `/api`

### Datasets

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/api/datasets` | Create a dataset with fields |
| `GET` | `/api/datasets` | List all datasets (with pagination) |
| `GET` | `/api/datasets/{id}` | Get a single dataset |
| `PUT` | `/api/datasets/{id}` | Update dataset and fields |
| `DELETE` | `/api/datasets/{id}` | Delete dataset and its fields |
| `GET` | `/api/datasets/search/{query}` | Search datasets by name/description |

### Metrics

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/api/metrics` | Create a metric |
| `GET` | `/api/metrics` | List all metrics |
| `GET` | `/api/metrics/{id}` | Get a single metric |
| `PUT` | `/api/metrics/{id}` | Update metric |
| `DELETE` | `/api/metrics/{id}` | Delete metric |

### Relationships

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/api/relationships` | Create a relationship/edge |
| `GET` | `/api/relationships` | List all relationships |
| `DELETE` | `/api/relationships/{id}` | Delete a relationship |

### System

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/health` | Health check |
| `GET` | `/spec` | Legacy: entire graph in React Flow format |
| `POST` | `/spec` | Legacy: bulk save graph (nodes + edges) |
| `GET` | `/api/export/osi` | Export OSI-compliant YAML (no UI state) |

---

## Backend Architecture

**Stack:** Python 3.12, FastAPI, SQLAlchemy (ORM), SQLite, Pydantic v2, UV

```
backend/
├── app/
│   ├── main.py              # FastAPI app factory, CORS, routers, legacy /spec endpoints
│   ├── api/
│   │   ├── __init__.py
│   │   ├── datasets.py      # Dataset CRUD routes
│   │   ├── metrics.py       # Metric CRUD routes
│   │   └── relationships.py
│   ├── core/
│   │   ├── config.py        # Pydantic BaseSettings (env-driven)
│   │   └── database.py      # SQLAlchemy engine + session factory
│   ├── models/              # Option B: domain-named modules
│   │   ├── __init__.py      # Re-exports: Dataset, Field, Metric, Relationship, AuditLog
│   │   ├── dataset.py       # Dataset, Field ORM models
│   │   ├── metric.py        # Metric ORM model
│   │   └── relationship.py  # Relationship, AuditLog ORM models
│   ├── schemas/             # Option B: domain-named modules
│   │   ├── __init__.py      # Re-exports: DatasetCreate, MetricCreate, etc.
│   │   ├── dataset.py       # DatasetCreate, DatasetUpdate, DatasetResponse, FieldSchema
│   │   ├── metric.py        # MetricCreate, MetricUpdate, MetricResponse
│   │   └── relationship.py  # RelationshipCreate, RelationshipResponse
│   └── crud/
│       └── crud.py          # DB operations, audit logging
├── scripts/
│   └── migrate.py           # One-time YAML → SQLite migration
└── run.py                   # Uvicorn entry point
```

**Package import convention (Option B):**
```python
# __init__.py re-exports keep all consumer imports at the package level:
from app.models import Dataset, Field       # never: from app.models.dataset import Dataset
from app.schemas import DatasetCreate       # never: from app.schemas.dataset import DatasetCreate
```

**Key design decisions:**
- SQLite for zero-config local persistence
- Pydantic v2 for strict validation at the API boundary
- `AuditLog` table tracks all mutations (entity_type, entity_id, action, changes as JSON)
- Legacy `/spec` endpoints translate between React Flow graph format and normalized DB schema for backward compatibility

---

## Frontend Architecture

**Stack:** React 18, TypeScript, Vite, React Flow (@xyflow/react), Zustand, Lucide Icons, Tailwind CSS

```
frontend/src/
├── App.tsx                    # Root: ReactFlow canvas, toolbar, search, modals
├── components/
│   ├── nodes/
│   │   ├── DatasetNode.tsx    # Dataset node card (columns, health indicator)
│   │   └── MetricNode.tsx     # Metric node card
│   ├── modals/
│   │   └── DatasetModal.tsx   # Create dataset form
│   ├── ContextMenu/
│   │   ├── ContextMenu.tsx    # Right-click menu on nodes
│   │   └── actions/
│   │       ├── ViewDetailsModal.tsx   # Read-only detail drawer
│   │       ├── EditMetadataModal.tsx  # Edit dataset/field metadata
│   │       └── DeleteConfirmDialog.tsx
│   ├── Breadcrumb.tsx         # Canvas navigation breadcrumb
│   └── Toast/
│       └── ToastProvider.tsx  # Global toast notifications
├── hooks/
│   ├── usePersistence.ts    # Load graph from backend on mount; save on change
│   ├── useLayout.ts         # Auto-layout via ELK.js (LEFT/RIGHT/TOP/BOTTOM)
│   ├── useNodeActions.ts    # Context menu action state machine
│   └── useFocusMode.ts      # Node focus / highlight mode
└── stores/
    ├── graphStore.ts        # Zustand: selected node for context actions
    └── contextMenuStore.ts  # Zustand: context menu position + target node
```

**Key design decisions:**
- Graph state lives in React Flow's own state (`useNodesState`, `useEdgesState`); Zustand stores only cross-component events (context menu, selected node)
- `usePersistence` drives backend sync: loads full graph via `GET /spec` on mount, and saves the full graph via `POST /spec` on every node/edge change (debounced)
- "Health" score on dataset nodes is computed as `min(field_count × 10, 100)` — a simple proxy for completeness
- Dataset creation goes directly to `POST /api/datasets` to get a backend-assigned UUID, then that ID is used for the React Flow node

---

## UI Features

| Feature | Description |
|---------|-------------|
| Canvas | Full-screen React Flow canvas with dot-grid background |
| Dataset nodes | Card with label, type badge, column list, health bar, field-level connection handles |
| Metric nodes | Compact pill with label and formula |
| Edges | Animated smoothstep arrows; purple for metric edges, grey for dataset-to-dataset |
| Auto Layout | ELK.js hierarchical layout triggered from bottom toolbar |
| Add Dataset | Modal form: name, type, description, owner, field list (name + type + PK flag) |
| Right-click menu | Context menu on any node: View Details, Edit Metadata, Add Field, Delete |
| Edit Metadata | Drawer to update dataset properties and per-field AI synonyms |
| Search | Top-right search bar filters nodes by name/type/description, hides non-matches |
| Toast notifications | Ephemeral success/error toasts from the ToastProvider |

---

## Data Persistence Flow

```
User drags node
      │
      ▼
React Flow onNodesChange
      │
      ▼
usePersistence (debounced 500ms)
      │
      ▼
POST /spec  ──► backend normalizes graph ──► SQLite (datasets, metrics, relationships)
      │
      ▼
GET /spec on page load ──► nodes + edges restored to canvas
```

---

## OSI Export Format

`GET /api/export/osi` returns semantic-only data (no UI positions):

```yaml
version: "1.0"
datasets:
  - id: "uuid"
    name: "fct_orders"
    type: "fact"
    description: "..."
    owner: "data-team"
    ai_context:
      instructions: "..."
      synonyms: ["orders", "purchases"]
    fields:
      - name: "order_id"
        data_type: "UUID"
        is_primary_key: true
        ai_synonyms: []
metrics:
  - id: "uuid"
    name: "Gross Merchandise Value"
    description: "..."
    formula: "SUM(amount)"
```

---

## Known Limitations (to address in Phase 2+)

- Backend sync uses full graph `POST /spec` on every change — not scalable for large graphs
- No debounce on edge creation; rapid connections may cause race conditions
- Health score is field-count-only; no validation of types or key consistency
- Legacy `/spec` endpoints should be deprecated once frontend migrates to `/api/*` routes fully
- No environment-based config for production (hardcoded `http://localhost:8000` in frontend)
- SQLite is single-writer; must migrate to Postgres for any multi-user scenario
