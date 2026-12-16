# Multi-stage, two runtime targets (api / worker) sharing one dependency
# install, selected via `docker build --target`. Both are stateless and
# configured entirely through SWARMFORGE_*/TEMPORAL_ADDRESS env vars (see
# app/api/config.py, app/durable/worker.py) — no baked-in secrets.

# The web interface (web/, React + Vite): built here, and only its static
# files go into the api image, which serves them at /app/
# (app/api/routers/web.py). Node isn't in the final image.
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web ./
RUN npm run build

FROM python:3.12-slim AS base
WORKDIR /app
COPY pyproject.toml ./
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./
# The one-time Zitadel seed script (deploy/seed_admin_org.py), so the
# installer can run it from the same image.
COPY deploy ./deploy
RUN pip install --no-cache-dir .
# Phase 5: run as an unprivileged user, never root, and don't write
# bytecode at runtime (docker-compose.yml mounts the filesystem read-only).
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin swarmforge
ENV PYTHONDONTWRITEBYTECODE=1
# A fresh named volume mounted onto this exact path (docker-compose.yml's
# swarmforge-deployment-state, for app/api/routers/deployment.py's
# persisted "added live" domains) is seeded from whatever is already
# here, ownership included — so this directory exists and is already
# swarmforge's before that volume is ever mounted over it, instead of
# the volume defaulting to root-owned and unwritable by this image's
# own non-root user.
RUN mkdir -p /var/lib/swarmforge/deployment-state \
    && chown swarmforge:swarmforge /var/lib/swarmforge/deployment-state
USER swarmforge

FROM base AS api
COPY --from=web /web/dist ./web/dist
EXPOSE 8000
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]

FROM base AS worker
CMD ["python", "-m", "app.durable.worker"]
