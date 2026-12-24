# Twiggy Genie — Backend

FastAPI commerce backend for the Twiggy Genie MCP food-ordering project.

## Setup

```powershell
uv venv
.venv\Scripts\activate
uv add fastapi "uvicorn[standard]" sqlalchemy pydantic-settings
Copy-Item .env.example .env
```

## Run the API

```powershell
uv run uvicorn app.main:app --reload
```

Health check: http://127.0.0.1:8000/health  
API docs: http://127.0.0.1:8000/docs

## Seed the supplied dataset

Place `restaurants.json`, `dishes.json`, and `intents.json` in `data/`, then run:

```powershell
uv run python scripts/seed.py
```

The seed script preserves the supplied restaurant and dish IDs and can be rerun safely to update records.
