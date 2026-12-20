"""Phase 9: how this deployment is currently reachable, and — when a
Zitadel system user is configured — a way to add another address live.

Everything here needs the `system_admin` role (a system administrator
of this deployment, granted in the platform org — app/api/auth.py's
`require_system_admin`); an organization admin gets 403.

`GET /v1/deployment/settings` (system admin): every issuer/host this API
currently accepts a login from (see app/api/config.py's
`trusted_issuers`), plus either the command to add another one by hand
(`scripts/dev_stack_up.sh`, which restarts Zitadel) or, when this
deployment has a Zitadel system user configured (see
app/api/zitadel_system.py), confirmation that `POST
/v1/deployment/domains` can add one with no restart at all.

It also returns where the operations tools are (Grafana, the Temporal
UI), which a system admin opens with the same login.

`POST /v1/deployment/domains` (system admin): registers a new domain with the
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

`GET /admin/deployment` now sends the browser to the web interface's
system area (/app/system/deployment) wherever the interface is built;
what follows describes the old page, still served without the built
interface and as `/admin/deployment?classic=1`.

`GET /admin/deployment` (no FastAPI auth dependency — it's a static HTML
shell, not data). When `Settings.zitadel_login_client_id` is set (see
deploy/ensure_login_app.py, which registers that OIDC app and prints
the value), it shows a "Log in" button that runs a standard
Authorization Code + PKCE flow entirely in the browser — no secret, no
backend involvement — and fills the token field itself; it still
accepts a token pasted by hand either way, for a deployment without
that app set up.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.api.auth import ROLE_SCOPES, AuthContext, require_system_admin
from app.api.config import Settings, get_settings
from app.api.schemas import (
    DeploymentDomainCreate,
    DeploymentDomainCreated,
    DeploymentSettingsRead,
    DeploymentTools,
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
    user: AuthContext = Depends(require_system_admin()),
) -> DeploymentSettingsRead:
    settings = get_settings()
    issuers = settings.trusted_issuers()
    return DeploymentSettingsRead(
        trusted_issuers=issuers,
        api_base_urls=[_api_base_for(i) for i in issuers],
        add_domain_command="./scripts/dev_stack_up.sh <new-host-or-ip>",
        can_add_domain_live=_system_api_ready(settings),
        tools=DeploymentTools(
            grafana_url=settings.grafana_url or None,
            temporal_ui_url=settings.temporal_ui_url or None,
        ),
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
    user: AuthContext = Depends(require_system_admin()),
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


_PAGE = r"""<!doctype html>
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
deployment has a Zitadel system user configured — lets a system admin
add another address right now, with no restart. Needs the
<code>system_admin</code> role; an organization admin is not enough.</p>
<div id="loginRow" style="display:none">
  <button id="login">Log in</button>
  <span style="color:#666"> — or paste a token instead:</span>
</div>
<label for="tok">System admin access token (Bearer)</label>
<input id="tok" type="password" autocomplete="off"
  placeholder="paste an access token with the system_admin role">
<button id="load">Load</button>
<div id="err"></div>
<div id="out"></div>
<script>
const LOGIN_CLIENT_ID = "__LOGIN_CLIENT_ID__";
const ZITADEL_BASE = location.protocol + '//' + location.hostname + ':8081';
const REDIRECT_URI = location.origin + location.pathname;
// The project doesn't assert roles by itself, so the sign-in asks for
// each role by name; the token then carries the ones the user holds.
const PKCE_SCOPE = 'openid profile email __ROLE_SCOPES__ ' +
  'urn:zitadel:iam:user:resourceowner urn:zitadel:iam:org:project:id:zitadel:aud';

function b64url(bytes) {
  let str = '';
  for (const b of bytes) str += String.fromCharCode(b);
  return btoa(str).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function randomString(len) {
  return b64url(crypto.getRandomValues(new Uint8Array(len)));
}

// crypto.subtle only exists in a "secure context" (https, or localhost) —
// this admin page is also reachable over plain http from a LAN address
// (see README.md), where the browser disables it entirely. A pure-JS
// SHA-256 keeps the PKCE S256 challenge (not the weaker "plain" method)
// working the same way on every address, instead of degrading security
// depending on which host loaded the page.
async function sha256(input) {
  if (crypto.subtle) {
    const data = new TextEncoder().encode(input);
    return new Uint8Array(await crypto.subtle.digest('SHA-256', data));
  }
  return sha256Pure(input);
}

function sha256Pure(str) {
  const K = [
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
    0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
    0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
    0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
    0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
    0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2,
  ];
  let h = [0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19];
  const bytes = new TextEncoder().encode(str);
  const bitLen = bytes.length * 8;
  const withOne = new Uint8Array(((bytes.length + 9 + 63) >> 6) << 6);
  withOne.set(bytes);
  withOne[bytes.length] = 0x80;
  const view = new DataView(withOne.buffer);
  view.setUint32(withOne.length - 4, bitLen >>> 0);
  view.setUint32(withOne.length - 8, Math.floor(bitLen / 0x100000000));

  const rotr = (x, n) => (x >>> n) | (x << (32 - n));
  const w = new Uint32Array(64);
  for (let offset = 0; offset < withOne.length; offset += 64) {
    for (let i = 0; i < 16; i++) w[i] = view.getUint32(offset + i * 4);
    for (let i = 16; i < 64; i++) {
      const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
      const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) | 0;
    }
    let [a, b, c, d, e, f, g, hh] = h;
    for (let i = 0; i < 64; i++) {
      const s1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
      const ch = (e & f) ^ (~e & g);
      const t1 = (hh + s1 + ch + K[i] + w[i]) | 0;
      const s0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const t2 = (s0 + maj) | 0;
      hh = g; g = f; f = e; e = (d + t1) | 0;
      d = c; c = b; b = a; a = (t1 + t2) | 0;
    }
    h = [h[0]+a, h[1]+b, h[2]+c, h[3]+d, h[4]+e, h[5]+f, h[6]+g, h[7]+hh].map(x => x | 0);
  }
  const out = new Uint8Array(32);
  const outView = new DataView(out.buffer);
  for (let i = 0; i < 8; i++) outView.setUint32(i * 4, h[i]);
  return out;
}

async function login() {
  const verifier = randomString(32);
  const state = randomString(16);
  sessionStorage.setItem('pkce_verifier', verifier);
  sessionStorage.setItem('pkce_state', state);
  const challenge = b64url(await sha256(verifier));
  const params = new URLSearchParams({
    client_id: LOGIN_CLIENT_ID,
    response_type: 'code',
    redirect_uri: REDIRECT_URI,
    scope: PKCE_SCOPE,
    code_challenge: challenge,
    code_challenge_method: 'S256',
    state: state,
  });
  location.href = ZITADEL_BASE + '/oauth/v2/authorize?' + params.toString();
}

async function handleCallback() {
  const params = new URLSearchParams(location.search);
  const code = params.get('code');
  const state = params.get('state');
  if (!code) return;
  history.replaceState(null, '', location.pathname);
  const expectedState = sessionStorage.getItem('pkce_state');
  const verifier = sessionStorage.getItem('pkce_verifier');
  sessionStorage.removeItem('pkce_state');
  sessionStorage.removeItem('pkce_verifier');
  if (!verifier || state !== expectedState) {
    document.getElementById('err').textContent = 'Login failed: state mismatch.';
    return;
  }
  const body = new URLSearchParams({
    grant_type: 'authorization_code',
    code: code,
    redirect_uri: REDIRECT_URI,
    client_id: LOGIN_CLIENT_ID,
    code_verifier: verifier,
  });
  const res = await fetch(ZITADEL_BASE + '/oauth/v2/token', {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: body.toString(),
  });
  const data = await res.json();
  if (!res.ok || !data.access_token) {
    document.getElementById('err').textContent =
      'Login failed: ' + (data.error_description || data.error || res.status);
    return;
  }
  document.getElementById('tok').value = data.access_token;
  load();
}

if (LOGIN_CLIENT_ID) {
  document.getElementById('loginRow').style.display = '';
  document.getElementById('login').onclick = login;
  handleCallback();
}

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
    '<h2>Operations tools</h2><ul id="tools"></ul>' +
    '<h2>Reachable at</h2><ul>' +
    lastData.api_base_urls.map(u => '<li><code>' + u + '</code></li>').join('') +
    '</ul><h2>Trusted token issuers</h2><ul>' +
    lastData.trusted_issuers.map(i => '<li><code>' + i + '</code></li>').join('') +
    '</ul>' + addSection;
  const tools = document.getElementById('tools');
  const links = [['Grafana (metrics, logs, traces, alerts)', (lastData.tools || {}).grafana_url],
                 ['Temporal UI (workflows)', (lastData.tools || {}).temporal_ui_url]];
  for (const [label, url] of links) {
    const li = document.createElement('li');
    if (url && /^https?:\/\//.test(url)) {
      const a = document.createElement('a');
      a.href = url; a.textContent = label; a.target = '_blank'; a.rel = 'noopener';
      li.appendChild(a);
    } else {
      li.textContent = label + ': not set up on this deployment';
    }
    tools.appendChild(li);
  }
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
        'Request failed: HTTP ' + res.status +
        (res.status === 403 ? ' (needs the system_admin role).' : '.');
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
async def deployment_settings_page(request: Request, classic: bool = False) -> Response:
    # The web interface's system area replaced this page (stage 4): send
    # the browser there. This page stays for a server without the built
    # interface, and as `?classic=1` for when the interface's own sign-in
    # isn't working.
    from app.api.routers import web

    # Zitadel's answer to the old page's own sign-in (?code=...) comes back
    # to this address: that one stays here.
    callback = "code" in request.query_params or "error" in request.query_params
    if not classic and not callback and web._dist() is not None:
        return RedirectResponse("/app/system/deployment", status_code=307)
    client_id = get_settings().zitadel_login_client_id
    # Not a secret (see Settings.zitadel_login_client_id's docstring) —
    # still escaped, since it ends up inside a `<script>` string literal.
    escaped_client_id = client_id.replace("\\", "\\\\").replace('"', '\\"')
    html = _PAGE.replace("__LOGIN_CLIENT_ID__", escaped_client_id).replace(
        "__ROLE_SCOPES__", ROLE_SCOPES
    )

    # The page's own PKCE token exchange (login(), handleCallback() above)
    # calls Zitadel directly from the browser at this request's own host —
    # which can be any of this deployment's trusted addresses (see
    # Settings.trusted_issuers), not just one fixed value — so this sets
    # its own connect-src rather than the app/security/headers.py default,
    # which the middleware leaves alone once a response already carries
    # this header.
    zitadel_origin = f"{request.url.scheme}://{request.url.hostname}:8081"
    csp = (
        "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
        f"connect-src 'self' {zitadel_origin}; frame-ancestors 'none'"
    )
    return HTMLResponse(html, headers={"content-security-policy": csp})
