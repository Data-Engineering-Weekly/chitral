# SynthLayer Backend - Python Package Structure

## 📁 Project Structure

```
backend/
├── app/                          # Main application package
│   ├── __init__.py              # Package initialization
│   ├── main.py                  # FastAPI app with router includes
│   ├── api/                     # API route modules
│   │   ├── __init__.py
│   │   ├── datasets.py          # Dataset CRUD endpoints
│   │   ├── metrics.py           # Metric CRUD endpoints
│   │   └── relationships.py     # Relationship CRUD endpoints
│   ├── core/                    # Core configuration
│   │   ├── __init__.py
│   │   ├── config.py            # Settings (Pydantic BaseSettings)
│   │   └── database.py          # SQLAlchemy setup
│   ├── models/                  # SQLAlchemy ORM models
│   │   ├── __init__.py
│   │   └── models.py            # Dataset, Metric, Relationship, etc.
│   ├── schemas/                 # Pydantic validation schemas
│   │   ├── __init__.py
│   │   └── schemas.py           # Request/Response models
│   └── crud/                    # Database operations
│       ├── __init__.py
│       └── crud.py              # CRUD functions
├── scripts/                     # Utility scripts
│   ├── __init__.py
│   └── migrate.py               # YAML to SQLite migration
├── run.py                       # Application entry point
├── synthlayer.db                  # SQLite database
├── spec.yaml                    # Legacy YAML file (for reference)
├── pyproject.toml               # UV project configuration
└── README_STRUCTURE.md          # This file
```

## 🚀 Running the Application

### Development Server
```bash
uv run run.py
```

The server will start on `http://localhost:8000` with auto-reload enabled.

### Migration Script
```bash
uv run scripts/migrate.py
```

## 📚 Package Organization

### `app/core/`
**Purpose:** Core application configuration and infrastructure

- **config.py**: Centralized settings using Pydantic BaseSettings
  - Database URL configuration
  - CORS origins
  - API prefix
  - App metadata (name, version, description)

- **database.py**: SQLAlchemy engine and session management
  - Database connection
  - Session factory
  - Dependency injection for routes

### `app/models/`
**Purpose:** SQLAlchemy ORM models (database schema)

- **models.py**: Database table definitions
  - `Dataset`: Dimension/fact/view tables
  - `Field`: Dataset columns
  - `Metric`: Calculated metrics
  - `Relationship`: Edges between nodes
  - `AuditLog`: Change tracking

### `app/schemas/`
**Purpose:** Pydantic models for request/response validation

- **schemas.py**: API contracts
  - `DatasetCreate`, `DatasetUpdate`, `DatasetResponse`
  - `MetricCreate`, `MetricUpdate`, `MetricResponse`
  - `RelationshipCreate`, `RelationshipResponse`
  - `FieldSchema`
  - `SuccessResponse`, `ErrorResponse`

### `app/crud/`
**Purpose:** Database operations (Create, Read, Update, Delete)

- **crud.py**: Business logic for data manipulation
  - Dataset operations
  - Metric operations
  - Relationship operations
  - Search functionality
  - Audit logging

### `app/api/`
**Purpose:** FastAPI route handlers (REST endpoints)

- **datasets.py**: `/api/datasets` endpoints
  - `POST /api/datasets` - Create dataset
  - `GET /api/datasets` - List datasets
  - `GET /api/datasets/{id}` - Get dataset
  - `PUT /api/datasets/{id}` - Update dataset
  - `DELETE /api/datasets/{id}` - Delete dataset
  - `GET /api/datasets/search/{query}` - Search datasets

- **metrics.py**: `/api/metrics` endpoints
  - Similar CRUD operations for metrics

- **relationships.py**: `/api/relationships` endpoints
  - Create, list, and delete relationships

### `app/main.py`
**Purpose:** FastAPI application factory

- Initializes FastAPI app with metadata from config
- Configures CORS middleware
- Includes API routers with prefix
- Provides legacy `/spec` endpoint for backward compatibility
- Provides `/api/export/osi` for OSI-compliant YAML export
- Health check endpoint

### `scripts/`
**Purpose:** Standalone utility scripts

- **migrate.py**: One-time migration from YAML to SQLite
  - Reads `spec.yaml`
  - Converts to OSI-compliant structure
  - Populates SQLite database

## 🎯 Benefits of This Structure

### 1. **Separation of Concerns**
- Each package has a single, well-defined responsibility
- Easy to locate and modify specific functionality

### 2. **Scalability**
- New API routes can be added as separate files in `app/api/`
- New models can be added to `app/models/`
- Configuration is centralized in `app/core/config.py`

### 3. **Testability**
- Each module can be tested independently
- Clear boundaries between layers (API → CRUD → Models)

### 4. **Maintainability**
- Modular structure makes codebase easier to navigate
- Changes to one component don't affect others
- Clear import paths (e.g., `from app.models import Dataset`)

### 5. **Best Practices**
- Follows FastAPI recommended project structure
- Uses dependency injection for database sessions
- Pydantic for validation and settings
- SQLAlchemy for ORM

## 🔧 Configuration

All configuration is centralized in `app/core/config.py`:

```python
from app.core.config import settings

# Access settings anywhere
database_url = settings.database_url
api_prefix = settings.api_prefix
```

Environment variables can be set in `.env` file:
```env
DATABASE_URL=sqlite:///./synthlayer.db
API_PREFIX=/api
```

## 📖 API Documentation

Visit `http://localhost:8000/docs` for interactive Swagger UI documentation.

The API is now organized by tags:
- **datasets**: Dataset management
- **metrics**: Metric management
- **relationships**: Relationship management

## 🔄 Migration from Old Structure

**Before:**
```
backend/
├── main.py (monolithic, 292 lines)
├── database.py
├── models.py
├── schemas.py
├── crud.py
└── migrate.py
```

**After:**
```
backend/
├── app/
│   ├── main.py (clean, 175 lines)
│   ├── api/ (modular routes)
│   ├── core/ (config + db)
│   ├── models/
│   ├── schemas/
│   └── crud/
├── scripts/
└── run.py
```

## 🎓 Import Examples

```python
# In API routes
from app.core.database import get_db
from app.schemas import DatasetCreate, DatasetResponse
from app.crud import crud

# In CRUD operations
from app.models import Dataset, Field
from app.schemas import DatasetCreate

# In models
from app.core.config import settings
```

## 🚧 Future Enhancements

- Add `app/services/` for complex business logic
- Add `app/utils/` for helper functions
- Add `tests/` directory mirroring `app/` structure
- Add `alembic/` for database migrations
- Add `app/middleware/` for custom middleware
