"""The API/SaaS layer's FastAPI app (Phase 2).

Run with: uvicorn app.api.main:app
Requires a running Postgres (see docker-compose.api.yml — migrate with
`alembic upgrade head`) and a running self-hosted Temporal server + worker
(see docker-compose.temporal.yml and app/durable/worker.py).

Auth/multi-tenancy is Phase 3; this layer is intentionally open for now.
"""

from fastapi import FastAPI

from app.api.routers import runs, swarms

app = FastAPI(title="SwarmForge Studio API", version="0.1.0")
app.include_router(swarms.router)
app.include_router(runs.router)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}
