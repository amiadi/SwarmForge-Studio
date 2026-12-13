"""Inbound webhook receivers (Phase 4). Unlike every other router, these
don't authenticate via a Zitadel bearer token — the caller is an
external system (GitHub, Slack, a CI job), not a human with a login.
Each kind authenticates itself differently:
- `/trigger/{token}`: the token itself is the whole credential (its hash
  is looked up against a `webhook_inbound` connection).
- `/github/{connection_id}`: GitHub's `X-Hub-Signature-256` HMAC, keyed
  by that connection's stored webhook secret.
- `/slack/{connection_id}`: Slack's `X-Slack-Signature`/
  `X-Slack-Request-Timestamp` HMAC, keyed by that connection's signing
  secret.

All three need the *raw* request body to verify a signature against, so
these take `Request` directly rather than a parsed Pydantic model.
"""

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api import service
from app.api.db import get_session, get_session_factory
from app.api.models import ConnectionKind
from app.api.ratelimit import limit_webhook_requests
from app.api.schemas import CredentialIn
from app.connectors import SlackConnector, verify_github_signature, verify_slack_signature
from app.security.audit import ACTOR_WEBHOOK, OUTCOME_DENIED, record_event, request_origin

logger = logging.getLogger(__name__)


async def _audit_webhook(
    request: Request,
    connection: service.Connection,
    action: str,
    outcome: str = "success",
    resource_type: str | None = "connection",
    resource_id: str | None = None,
    details: dict | None = None,
) -> None:
    """Webhook callers aren't users: the actor is the connection whose
    credential (trigger token or signing secret) the request used.
    """
    ip, user_agent = request_origin(request)
    await record_event(
        org_id=connection.org_id,
        action=action,
        outcome=outcome,
        actor_type=ACTOR_WEBHOOK,
        actor_id=f"connection:{connection.id}",
        resource_type=resource_type,
        resource_id=resource_id or connection.id,
        ip_address=ip,
        user_agent=user_agent,
        details={"kind": connection.kind.value, **(details or {})},
    )

router = APIRouter(
    prefix="/v1/webhooks", tags=["webhooks"], dependencies=[Depends(limit_webhook_requests)]
)


@router.post("/trigger/{token}", status_code=202)
async def trigger_webhook(
    token: str, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    connection = await service.find_inbound_webhook_connection(session, token)
    if connection is None:
        raise HTTPException(status_code=404, detail="no such webhook trigger")

    body = await request.json() if await request.body() else {}
    task = body.get("task")
    if not task:
        raise HTTPException(status_code=400, detail="'task' is required")
    credential = CredentialIn(**body["credential"]) if body.get("credential") else None

    try:
        run = await service.trigger_run_from_webhook(session, connection, task, credential)
    except ValueError as exc:
        await _audit_webhook(
            request, connection, "webhook.run_start", "failure", details={"reason": str(exc)}
        )
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await _audit_webhook(
        request, connection, "webhook.run_start", resource_type="run", resource_id=run.id
    )
    return {"run_id": run.id, "status": run.status.value}


@router.post("/github/{connection_id}", status_code=202)
async def github_webhook(
    connection_id: str, request: Request, session: AsyncSession = Depends(get_session)
) -> dict:
    body = await request.body()
    try:
        connection = await session.get(service.Connection, connection_id)
    except Exception as exc:  # pragma: no cover - defensive, should not hit with a valid id
        raise HTTPException(status_code=404, detail="no such connection") from exc
    if connection is None or connection.kind != ConnectionKind.github:
        raise HTTPException(status_code=404, detail="no such connection")

    secret_payload = service.decrypt_connection_secret(connection)
    webhook_secret = secret_payload.get("webhook_secret")
    if not webhook_secret or not verify_github_signature(
        body, request.headers.get("X-Hub-Signature-256"), webhook_secret
    ):
        await _audit_webhook(request, connection, "webhook.signature_invalid", OUTCOME_DENIED)
        raise HTTPException(status_code=401, detail="invalid signature")

    event = request.headers.get("X-GitHub-Event", "")
    payload = await request.json()
    swarm_id = connection.config.get("swarm_id")
    if event == "pull_request" and payload.get("action") in ("opened", "reopened") and swarm_id:
        pr = payload["pull_request"]
        task = f"Review pull request #{pr['number']}: {pr['title']}\n\n{pr.get('body') or ''}"
        try:
            run = await service.trigger_run_from_webhook(session, connection, task, None)
        except ValueError as exc:
            logger.warning("github webhook %s: %s", connection_id, exc)
            await _audit_webhook(
                request, connection, "webhook.run_start", "failure", details={"reason": str(exc)}
            )
            return {"status": "ignored", "reason": str(exc)}
        await _audit_webhook(
            request, connection, "webhook.run_start", resource_type="run", resource_id=run.id
        )
        return {"status": "triggered", "run_id": run.id}

    return {"status": "ignored", "event": event}


@router.post("/slack/{connection_id}", status_code=202)
async def slack_webhook(
    connection_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> dict:
    body = await request.body()
    connection = await session.get(service.Connection, connection_id)
    if connection is None or connection.kind != ConnectionKind.slack:
        raise HTTPException(status_code=404, detail="no such connection")

    secret_payload = service.decrypt_connection_secret(connection)
    signing_secret = secret_payload.get("signing_secret")
    if not signing_secret or not verify_slack_signature(
        body,
        request.headers.get("X-Slack-Request-Timestamp"),
        request.headers.get("X-Slack-Signature"),
        signing_secret,
    ):
        await _audit_webhook(request, connection, "webhook.signature_invalid", OUTCOME_DENIED)
        raise HTTPException(status_code=401, detail="invalid signature")

    form = await request.form()
    task = str(form.get("text", ""))
    channel = str(form.get("channel_id", ""))
    if not task:
        return {"text": "Usage: /swarmforge <task description>"}

    asyncio.create_task(
        _run_and_post_to_slack(session_factory, connection_id, task, channel, secret_payload)
    )
    return {"response_type": "ephemeral", "text": f"Starting a run for: {task}"}


async def _run_and_post_to_slack(
    session_factory: async_sessionmaker[AsyncSession],
    connection_id: str,
    task: str,
    channel: str,
    secret_payload: dict,
) -> None:
    """Runs in the background, outside the request/response cycle: Slack
    needs a response within 3 seconds, long before a swarm run finishes.
    Needs its own DB session since the request's is closed by then.
    """
    try:
        async with session_factory() as session:
            connection = await session.get(service.Connection, connection_id)
            if connection is None:
                return
            try:
                run = await service.trigger_run_from_webhook(session, connection, task, None)
            except ValueError as exc:
                await SlackConnector(secret_payload["bot_token"]).post_message(
                    channel, f"Couldn't start a run: {exc}"
                )
                return

            for _ in range(60):  # poll up to ~60s; see _sync_run_from_temporal's write-through
                await asyncio.sleep(1)
                run = await service.get_run(session, connection.org_id, run.id)
                if run.status in (service.RunStatus.succeeded, service.RunStatus.failed):
                    break

        slack = SlackConnector(secret_payload["bot_token"])
        if run.status == service.RunStatus.succeeded:
            await slack.post_message(channel, f"Run finished: {run.result}")
        else:
            await slack.post_message(channel, f"Run failed: {run.error}")
    except Exception:
        logger.exception("failed handling Slack-triggered run for connection %s", connection_id)
