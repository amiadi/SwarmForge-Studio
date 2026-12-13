"""The API/SaaS layer's FastAPI app (Phase 2 + 3).

Run with: uvicorn app.api.main:app
Requires a running Postgres (see docker-compose.api.yml — migrate with
`alembic upgrade head`), a running self-hosted Temporal server + worker
(see docker-compose.temporal.yml and app/durable/worker.py), and a
running self-hosted Zitadel instance (see docker-compose.yml) as the OIDC
issuer — see app/api/auth.py and README.md's "Auth & multi-tenancy"
section for the Zitadel-side setup (Project, roles, orgs).
"""

from fastapi import Depends, FastAPI

from app.api.auth import AuthContext, get_current_user
from app.api.routers import runs, swarms

app = FastAPI(title="SwarmForge Studio API", version="0.1.0")
app.include_router(swarms.router)
app.include_router(runs.router)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/v1/me")
async def me(user: AuthContext = Depends(get_current_user)) -> dict[str, object]:
    return {"user_id": user.user_id, "org_id": user.org_id, "roles": sorted(user.roles)}
