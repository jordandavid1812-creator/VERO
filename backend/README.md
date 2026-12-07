# Vero backend

FastAPI + SQLAlchemy 2 + Alembic. Dependencies are managed with `uv` and pinned in `uv.lock`.

```bash
uv sync                      # install (incl. dev tools)
uv run vero                  # API on http://127.0.0.1:8000 (migrations run at startup)
uv run pytest -q             # tests
uv run ruff check src tests && uv run mypy
```

Configuration is read from `VERO_*` environment variables (see `../.env.example`
and `src/vero/config.py`). See the top-level `README.md` and `SECURITY.md`.
