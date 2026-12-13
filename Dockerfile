# Multi-stage, two runtime targets (api / worker) sharing one dependency
# install, selected via `docker build --target`. Both are stateless and
# configured entirely through SWARMFORGE_*/TEMPORAL_ADDRESS env vars (see
# app/api/config.py, app/durable/worker.py) — no baked-in secrets.

FROM python:3.12-slim AS base
WORKDIR /app
COPY pyproject.toml ./
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./
RUN pip install --no-cache-dir .

FROM base AS api
EXPOSE 8000
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]

FROM base AS worker
CMD ["python", "-m", "app.durable.worker"]
