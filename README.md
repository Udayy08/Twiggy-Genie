# Twiggy Genie

MCP-powered AI food-ordering platform built with FastAPI, SQLAlchemy 2.0, Pydantic, and SQLite.

## Spice-Level Convention

Dishes in `backend/data/dishes.json` carry an integer `spice_level` from `0` to `5`. Twiggy Genie defines the following application-level convention:

| Level | Meaning |
| :--- | :--- |
| `0` | No spice |
| `1` | Very mild |
| `2` | Mild |
| `3` | Medium |
| `4` | Hot |
| `5` | Very hot |

A diner's `max_spice_level` on a cart item is optional (`0`–`5` or `null`):
- `0`: only level-`0` dishes are allowed.
- `3`: levels `0`–`3` are allowed.
- `null` (`None`): no spice restriction is enforced.

## Database Migration (Existing SQLite Databases)

`Base.metadata.create_all()` creates missing tables on startup, but does **not** add new columns to an existing `cart_items` table. To safely add `max_spice_level` to an existing SQLite database without deleting or recreating it, run:

```powershell
cd backend
python scripts/migrate_cart_spice.py
```

The script is idempotent:
- If `cart_items` does not exist yet, it creates the missing tables.
- If `cart_items` exists without `max_spice_level`, it runs `ALTER TABLE cart_items ADD COLUMN max_spice_level INTEGER CHECK (max_spice_level IS NULL OR (max_spice_level >= 0 AND max_spice_level <= 5))`.
- If `max_spice_level` is already present, it exits without modifying data.
