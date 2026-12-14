"""Phase 9: a read-only view of how this deployment is currently reachable.

`GET /v1/deployment/settings` (admin): every issuer/host this API
currently accepts a login from (see app/api/config.py's
`trusted_issuers`), plus the command to add another one. It reports what
this process was actually started with — nothing here changes live
configuration, and nothing here lets a caller restart or reconfigure
Zitadel: that stays an operator action (scripts/dev_stack_up.sh), not an
API call, because doing it from inside this container would need either
control of the Docker host (a far bigger privilege than anything else
this API holds) or a stored Zitadel instance-admin credential (a new,
standing secret this API doesn't otherwise need). A future real-domain
switch is a deploy-time (installer) decision for the same reason — see
docs/deployment/README.md.

`GET /admin/deployment` (no FastAPI auth dependency — it's a static HTML
shell, not data; it calls the JSON endpoint above with a token the admin
pastes in, since this project has no browser session/cookie login of its
own to piggyback on yet).
"""

from urllib.parse import urlsplit

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse

from app.api.auth import AuthContext, require_role
from app.api.config import get_settings
from app.api.schemas import DeploymentSettingsRead

router = APIRouter(tags=["deployment"])


def _api_base_for(issuer: str) -> str:
    """Best-effort: this deployment's dev stack always runs the API on
    port 8000 of the same host as Zitadel's 8081 (see docker-compose.yml)
    — not true in every deployment, so this is a convenience guess, not
    something to trust for anything security-sensitive.
    """
    host = urlsplit(issuer).hostname or issuer
    return f"http://{host}:8000"


@router.get("/v1/deployment/settings", response_model=DeploymentSettingsRead)
async def get_deployment_settings(
    user: AuthContext = Depends(require_role("admin")),
) -> DeploymentSettingsRead:
    issuers = get_settings().trusted_issuers()
    return DeploymentSettingsRead(
        trusted_issuers=issuers,
        api_base_urls=[_api_base_for(i) for i in issuers],
        add_domain_command="./scripts/dev_stack_up.sh <new-host-or-ip>",
    )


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
  #err { color: #b00020; }
</style>
</head>
<body>
<h1>Deployment settings</h1>
<p>Read-only: shows how this API is currently reachable. Adding another
address is an operator step, not something this page can do for you —
see the command at the bottom once loaded.</p>
<label for="tok">Admin access token (Bearer)</label>
<input id="tok" type="password" autocomplete="off"
  placeholder="paste an access token with the admin role">
<button id="load">Load</button>
<div id="err"></div>
<div id="out"></div>
<script>
document.getElementById('load').onclick = async () => {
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
    const data = await res.json();
    out.innerHTML =
      '<h2>Reachable at</h2><ul>' +
      data.api_base_urls.map(u => '<li><code>' + u + '</code></li>').join('') +
      '</ul><h2>Trusted token issuers</h2><ul>' +
      data.trusted_issuers.map(i => '<li><code>' + i + '</code></li>').join('') +
      '</ul><h2>Add another address</h2><pre>' + data.add_domain_command + '</pre>';
  } catch (e) {
    err.textContent = 'Request failed: ' + e;
  }
};
</script>
</body>
</html>
"""


@router.get("/admin/deployment", response_class=HTMLResponse, include_in_schema=False)
async def deployment_settings_page() -> str:
    return _PAGE
