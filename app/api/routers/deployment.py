"""Phase 9: how this deployment is currently reachable, and — when a
Zitadel system user is configured — a way to add another address live.

`GET /v1/deployment/settings` (admin): every issuer/host this API
currently accepts a login from (see app/api/config.py's
`trusted_issuers`), plus either the command to add another one by hand
(`scripts/dev_stack_up.sh`, which restarts Zitadel) or, when this
deployment has a Zitadel system user configured (see
app/api/zitadel_system.py), confirmation that `POST
/v1/deployment/domains` can add one with no restart at all.

`POST /v1/deployment/domains` (admin): registers a new domain with the
running Zitadel instance right now — no restart — then persists it
(`Settings.deployment_state_path`) so this API's own token check trusts
it immediately too, and keeps trusting it after this process restarts.
Returns 501 if no system user is configured for this deployment (the
dev-stack default; see docker-compose.yml's
SWARMFORGE_ZITADEL_SYSTEMAPIUSERS_JSON for how an operator turns it on),
422 for a malformed domain, and 502 if Zitadel itself rejects or can't
be reached for the call. Every call is written to the audit log,
success or failure, the same as any other admin action
(app/security/audit.py).

`GET /admin/deployment` (no FastAPI auth dependency — it's a static HTML
shell, not data; it calls the JSON endpoints above with a token the
admin pastes in, since this project has no browser session/cookie login
of its own to piggyback on yet).
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.api.auth import AuthContext, require_role
from app.api.config import Settings, get_settings
from app.api.schemas import (
    DeploymentDomainCreate,
    DeploymentDomainCreated,
    DeploymentSettingsRead,
)
from app.api.zitadel_system import DomainRejected, SystemApiNotConfigured, add_instance_domain
from app.security.audit import audit_user_action

router = APIRouter(tags=["deployment"])


def _api_base_for(issuer: str) -> str:
    """Best-effort: this deployment's dev stack always runs the API on
    port 8000 of the same host as Zitadel's 8081 (see docker-compose.yml)
    — not true in every deployment, so this is a convenience guess, not
    something to trust for anything security-sensitive.
    """
    host = urlsplit(issuer).hostname or issuer
    return f"http://{host}:8000"


def _system_api_ready(settings: Settings) -> bool:
    return bool(
        settings.zitadel_system_user_id
        and settings.zitadel_system_key_path
        and settings.zitadel_system_api_url
        and settings.deployment_state_path
    )


@router.get("/v1/deployment/settings", response_model=DeploymentSettingsRead)
async def get_deployment_settings(
    user: AuthContext = Depends(require_role("admin")),
) -> DeploymentSettingsRead:
    settings = get_settings()
    issuers = settings.trusted_issuers()
    return DeploymentSettingsRead(
        trusted_issuers=issuers,
        api_base_urls=[_api_base_for(i) for i in issuers],
        add_domain_command="./scripts/dev_stack_up.sh <new-host-or-ip>",
        can_add_domain_live=_system_api_ready(settings),
    )


def _persist_issuer(state_path: str, issuer: str) -> None:
    path = Path(state_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(path.read_text()) if path.exists() else {}
    except (OSError, ValueError):
        data = {}
    added = set(data.get("added_issuers", []))
    added.add(issuer)
    data["added_issuers"] = sorted(added)
    path.write_text(json.dumps(data))


@router.post("/v1/deployment/domains", response_model=DeploymentDomainCreated)
async def add_deployment_domain(
    body: DeploymentDomainCreate,
    request: Request,
    user: AuthContext = Depends(require_role("admin")),
) -> DeploymentDomainCreated:
    settings = get_settings()
    if not _system_api_ready(settings):
        raise HTTPException(
            status_code=501,
            detail=(
                "this deployment has no Zitadel system user configured — "
                "see docker-compose.yml's SWARMFORGE_ZITADEL_SYSTEMAPIUSERS_JSON, "
                "or use ./scripts/dev_stack_up.sh <host> instead"
            ),
        )

    try:
        domain = await add_instance_domain(settings, body.domain)
    except DomainRejected as exc:
        await audit_user_action(
            request,
            user,
            "deployment.domain.add",
            outcome="failure",
            resource_type="deployment_domain",
            resource_id=body.domain,
            details={"reason": str(exc)},
        )
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except SystemApiNotConfigured as exc:
        await audit_user_action(
            request,
            user,
            "deployment.domain.add",
            outcome="failure",
            resource_type="deployment_domain",
            resource_id=body.domain,
            details={"reason": str(exc)},
        )
        raise HTTPException(status_code=501, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - translated to a 502, still re-raised for logs
        await audit_user_action(
            request,
            user,
            "deployment.domain.add",
            outcome="failure",
            resource_type="deployment_domain",
            resource_id=body.domain,
            details={"reason": str(exc)},
        )
        raise HTTPException(status_code=502, detail=f"Zitadel rejected this: {exc}") from exc

    issuer = f"http://{domain}:8081"
    _persist_issuer(settings.deployment_state_path, issuer)

    await audit_user_action(
        request,
        user,
        "deployment.domain.add",
        resource_type="deployment_domain",
        resource_id=domain,
    )

    return DeploymentDomainCreated(domain=domain, trusted_issuers=settings.trusted_issuers())


_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>SwarmForge Studio — Deployment</title>
<style>
  body { font: 14px/1.5 -apple-system, sans-serif; max-width: 640px; margin: 2rem auto; }
  body { padding: 0 1rem; }
  h1 { font-size: 1.1rem; }
  input { width: 100%; box-sizing: border-box; padding: .4rem; margin: .25rem 0 1rem; }
  code, pre { background: #f0f0f0; padding: .15rem .35rem; border-radius: 3px; }
  pre { padding: .75rem; overflow-x: auto; }
  ul { padding-left: 1.25rem; }
  #err, #addErr { color: #b00020; }
  #addOk { color: #0a7a2c; }
  button { padding: .4rem .9rem; }
</style>
</head>
<body>
<h1>Deployment settings</h1>
<p>Shows how this API is currently reachable, and — when this
deployment has a Zitadel system user configured — lets an admin add
another address right now, with no restart.</p>
<label for="tok">Admin access token (Bearer)</label>
<input id="tok" type="password" autocomplete="off"
  placeholder="paste an access token with the admin role">
<button id="load">Load</button>
<div id="err"></div>
<div id="out"></div>
<script>
let lastData = null;

function render() {
  const out = document.getElementById('out');
  const addSection = lastData.can_add_domain_live
    ? '<h2>Add another address</h2>' +
      '<label for="newDomain">New host or IP</label>' +
      '<input id="newDomain" placeholder="e.g. 192.168.1.50 or my.domain">' +
      '<button id="add">Add</button>' +
      '<div id="addErr"></div><div id="addOk"></div>'
    : '<h2>Add another address</h2><pre>' + lastData.add_domain_command + '</pre>';
  out.innerHTML =
    '<h2>Reachable at</h2><ul>' +
    lastData.api_base_urls.map(u => '<li><code>' + u + '</code></li>').join('') +
    '</ul><h2>Trusted token issuers</h2><ul>' +
    lastData.trusted_issuers.map(i => '<li><code>' + i + '</code></li>').join('') +
    '</ul>' + addSection;
  if (lastData.can_add_domain_live) {
    document.getElementById('add').onclick = addDomain;
  }
}

async function addDomain() {
  const token = document.getElementById('tok').value.trim();
  const domain = document.getElementById('newDomain').value.trim();
  const addErr = document.getElementById('addErr');
  const addOk = document.getElementById('addOk');
  addErr.textContent = '';
  addOk.textContent = '';
  if (!domain) { addErr.textContent = 'Enter a host or IP first.'; return; }
  try {
    const res = await fetch('/v1/deployment/domains', {
      method: 'POST',
      headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
      body: JSON.stringify({ domain }),
    });
    const data = await res.json();
    if (!res.ok) {
      addErr.textContent = 'Failed: HTTP ' + res.status + ' — ' + (data.detail || '');
      return;
    }
    addOk.textContent = 'Added ' + data.domain + '. Reloading...';
    lastData.trusted_issuers = data.trusted_issuers;
    setTimeout(load, 600);
  } catch (e) {
    addErr.textContent = 'Request failed: ' + e;
  }
}

async function load() {
  const err = document.getElementById('err');
  const out = document.getElementById('out');
  err.textContent = '';
  out.innerHTML = '';
  const token = document.getElementById('tok').value.trim();
  if (!token) { err.textContent = 'Paste a token first.'; return; }
  try {
    const res = await fetch('/v1/deployment/settings', {
      headers: { Authorization: 'Bearer ' + token },
    });
    if (!res.ok) {
      err.textContent =
        'Request failed: HTTP ' + res.status + ' (needs the admin role in some org).';
      return;
    }
    lastData = await res.json();
    render();
  } catch (e) {
    err.textContent = 'Request failed: ' + e;
  }
}

document.getElementById('load').onclick = load;
</script>
</body>
</html>
"""


@router.get("/admin/deployment", response_class=HTMLResponse, include_in_schema=False)
async def deployment_settings_page() -> str:
    return _PAGE
