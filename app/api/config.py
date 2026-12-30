"""Settings for the API/SaaS layer (Phase 2), read from the environment.

Everything here is infrastructure config (where Postgres and Temporal
are) — never a credential for calling an LLM. BYOK/BYOS/local-model
credentials always come from the caller, per request (see
`app/providers/base.py`'s `LLMProvider` docstring); the API never reads
one from the environment or stores one.
"""

import json
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SWARMFORGE_")

    database_url: str = "postgresql+asyncpg://swarmforge:swarmforge@localhost:5433/swarmforge"
    temporal_address: str = "localhost:7233"
    # The longest `turn_timeout_seconds` a swarm may set: how long one
    # agent turn can hold a worker thread. Checked when a swarm is saved,
    # and applied again when a run starts, so lowering it reaches swarms
    # saved before. The worker reads it too, for scheduled runs.
    max_turn_timeout_seconds: int = Field(default=3600, ge=60)

    # Phase 3: self-hosted Zitadel is the OIDC issuer. `zitadel_issuer` is
    # its base URL (e.g. http://localhost:8081) and must match the `iss`
    # claim on Zitadel's tokens exactly — Zitadel is multi-tenant and
    # resolves which instance is being asked for from the request's own
    # Host header, not the URL, so the issuer is also the Host header
    # every request (including the JWKS fetch below) must carry.
    #
    # `zitadel_jwks_url` overrides *where* the JWKS is fetched from
    # without changing that required Host header — needed in Docker
    # Compose, where "localhost" (the issuer seen by browsers/API
    # clients) means something different from inside the api container
    # than it does on the host, so the JWKS has to be fetched from the
    # zitadel service's own docker-network address instead. Tests set
    # this too, to serve their own fake JWKS.
    zitadel_issuer: str = "http://localhost:8081"
    zitadel_jwks_url: str | None = None
    zitadel_audience: str | None = None
    # Extra issuer values to accept alongside `zitadel_issuer`, comma
    # separated — e.g. the same self-hosted Zitadel reachable at both
    # "http://localhost:8081" and "http://192.168.1.50:8081" (see
    # docker-compose.yml's SWARMFORGE_EXTRA_DOMAINS). All of them must
    # already be domains Zitadel itself recognizes (its own
    # ExternalDomain plus any accumulated via repeated
    # start-from-init boots, or added live — see
    # scripts/dev_stack_up.sh and app/api/routers/deployment.py), or
    # tokens from them would have failed Zitadel's own instance
    # resolution before ever reaching this check.
    zitadel_extra_issuers: str = ""
    # Where POST /v1/deployment/domains (app/api/routers/deployment.py)
    # persists a domain added live, so it's still trusted after this
    # process restarts, and other requests in this same process see it
    # immediately. Empty (the default, and every test) disables that
    # endpoint's write path — see `zitadel_system.py`'s docstring for
    # why it needs its own credential anyway.
    deployment_state_path: str = ""

    # Phase 9 (deployment.py's "add a domain" action): a Zitadel System
    # API user, authenticated by signing a short-lived JWT with this
    # private key — never a password or a long-lived API token. See
    # app/api/zitadel_system.py's docstring for the whole design (why a
    # dedicated system user beats reusing a human admin's credential,
    # what the key can and can't do). All three unset (the default, and
    # every test) disables the live "add a domain" action; the rest of
    # this API works the same either way.
    zitadel_system_user_id: str | None = None
    zitadel_system_key_path: str | None = None
    zitadel_system_api_url: str | None = None

    # Org member management (`/v1/members`, app/api/zitadel_members.py):
    # this API invites, re-roles and removes an org's members through
    # Zitadel's own APIs. The credential is a Personal Access Token of a
    # Zitadel service account with the instance role IAM_USER_MANAGER,
    # read from this file on every call (unset: the system user above is
    # used if configured, else /v1/members answers 501). `zitadel_api_url`
    # is where to reach Zitadel's API (default: the system API URL, the
    # JWKS host, or the issuer). The project is found by id, or by name.
    zitadel_api_token_path: str | None = None
    zitadel_api_url: str | None = None
    zitadel_project_id: str | None = None
    zitadel_project_name: str = "SwarmForge Studio API"
    # "email": Zitadel emails a new member their invitation (needs a mail
    # server set up in Zitadel: deploy/ensure_smtp.py). "link": no mail is
    # sent; the API returns an invitation link for the admin to pass on.
    member_invites: str = "email"
    # Where an invitation link points. Link mode: default is Zitadel's
    # hosted login at the issuer, /ui/v2/login/verify. Email mode: unset
    # means Zitadel's own invite page; set, the emailed link points here.
    zitadel_invite_url: str | None = None
    # Sign-up (app/api/signup.py, docs/deployment/signup.md): people
    # create their own account, alone ("individual") or with a new
    # organization they're the first admin of ("org"). Off unless turned
    # on. Needs Zitadel to email (member_invites "email"), the admin API
    # account (zitadel_admin_token_path) and the member-management one.
    signup_enabled: bool = False
    # Which kinds may sign up, comma-separated: "individual", "org".
    signup_kinds: str = "individual,org"
    # The Zitadel org individuals' accounts live in (the installer makes
    # it). They have no role there: they work in their personal space.
    # Unset, individuals can't sign up.
    signup_individuals_org_id: str | None = None
    # The terms and privacy notice people accept when they sign up, and
    # the version they accept (kept in the audit log). Unset addresses:
    # nobody can sign up, since there's nothing to accept.
    terms_url: str | None = None
    privacy_url: str | None = None
    terms_version: str = "1"
    signup_rate_limit_per_minute: int = 5
    # Bot protection (app/api/signup_guard.py, docs/deployment/signup.md).
    # Proof of work: the browser searches up to this many SHA-256 hashes
    # (about a second at the default).
    signup_pow_max_number: int = 200_000
    signup_pow_minutes: int = 10
    # Limits, counted in the database so they hold across API replicas.
    signup_max_per_hour: int = 50
    signup_max_per_ip_per_hour: int = 10
    signup_max_per_email_per_day: int = 3
    signup_max_per_domain_per_hour: int = 20
    # Domains (comma-separated). Allowed, when set: only those may sign
    # up (subdomains too). Blocked: added to the built-in list of
    # throwaway-mail domains (app/api/data/disposable_domains.txt).
    signup_allowed_domains: str = ""
    signup_blocked_domains: str = ""
    # A sign-up whose invitation nobody opened is removed after this many
    # hours (the account, and the org it made); 0 keeps them.
    signup_unverified_hours: int = 24
    signup_sweep_minutes: int = 60
    # Optional extra check by an outside service, besides the proof of
    # work: "turnstile" (Cloudflare) or "recaptcha" (Google). Both send
    # the person's browser to that company; off by default.
    signup_captcha: str = ""
    signup_captcha_site_key: str | None = None
    signup_captcha_secret_path: str | None = None

    # Zitadel's address as people's browsers reach it, when it differs
    # from the issuer the API uses (the dev stack's issuer is localhost;
    # scripts/dev_stack_up.sh sets this to its LAN address or domain).
    # Set, invitation links open Zitadel's invite page there.
    zitadel_public_url: str | None = None

    # The OIDC app /admin/deployment's "Log in" button uses (Authorization
    # Code + PKCE, no secret — see deploy/ensure_login_app.py, which
    # registers it and also doubles as a template for any other client
    # logging a person into SwarmForge). A client_id is not secret: every
    # browser sees it in the login redirect. Empty (the default, and every
    # test) means the button isn't shown; pasting a token still works.
    zitadel_login_client_id: str = ""

    # The web interface (app/api/routers/web.py), served at /app. Its own
    # sign-in app (a public client, Authorization Code + PKCE): what
    # deploy/ensure_system_access.py --web-url creates, which the
    # installer sets here. Empty: it uses `zitadel_login_client_id` (the
    # dev stack's app, deploy/ensure_login_app.py).
    web_client_id: str = ""
    # Where the built interface is (`npm run build` in web/ writes
    # web/dist; the api image has it at /app/web/dist). Missing: /app
    # answers 404 saying so, and the API works as before.
    web_dir: str = "web/dist"

    # Phase 4: connector credentials (a GitHub token, a Slack bot token,
    # ...) are different from an LLM run credential — nothing calls them
    # per-request on a caller's behalf; the platform holds them to act as
    # that org's integration in the background (reacting to a webhook,
    # posting to Slack later). They're genuinely stored, encrypted at
    # rest with this key, unlike LLM credentials (see this file's
    # docstring) which are never stored at all. Generate with
    # `Fernet.generate_key()`; losing it makes every stored connector
    # credential unrecoverable, so back it up like any other secret.
    secrets_key: str | None = None
    # Phase 5: a key ring for rotation — comma-separated keys, primary
    # first (or the same list in a file, one per line). See
    # app/api/secrets.py and docs/security/key-management.md.
    secrets_keys: str | None = None
    secrets_keys_file: str | None = None

    # Encryption of every payload the API and worker hand to Temporal —
    # workflow and activity inputs and results, and error messages — so
    # Temporal's database and UI hold only ciphertext (app/durable/
    # codec.py). "auto" encrypts whenever a key is configured, "required"
    # refuses to start a client or worker without one, "off" never
    # encrypts. The keys are `temporal_payload_keys` (comma-separated,
    # primary first) when set, otherwise the secrets key ring above. The
    # API and the worker must use the same keys.
    temporal_payload_encryption: Literal["auto", "required", "off"] = "auto"
    temporal_payload_keys: str | None = None

    # Phase 5: limits on every tool call an agent makes (app/security/
    # sandbox.py). An org's tool policy can lower these for its own runs,
    # never raise them. `plugin_tool_isolation="subprocess"` runs tools
    # from pip-installed plugins (app/tools/plugins.py) in a separate,
    # resource-limited process; "in_process" turns that off.
    tool_timeout_seconds: float = 60.0
    tool_max_output_chars: int = 20_000
    tool_memory_mb: int = 1024
    # Environment variables (comma-separated names) passed through to an
    # isolated tool process; nothing else from the worker's environment is.
    tool_env_passthrough: str = ""
    plugin_tool_isolation: Literal["subprocess", "in_process"] = "subprocess"
    # Kernel-level isolation for isolated tool calls
    # (app/security/kernel_sandbox.py): "strict" refuses to run an
    # isolated tool where this host can't enforce it (and always isolates
    # plugin tools, whatever plugin_tool_isolation says); "best_effort"
    # applies what the kernel offers and logs what's missing; "off" keeps
    # only the process limits above.
    tool_sandbox: Literal["strict", "best_effort", "off"] = "strict"
    # Where each tool call gets its own working directory, under one
    # private directory per org (or personal user). Empty = a
    # "swarmforge-tools" folder in the system temp directory.
    tool_workspace_root: str = ""
    # Extra paths (comma-separated) an isolated tool may read, on top of
    # the Python runtime, its import path and a few system directories.
    tool_sandbox_read_paths: str = ""
    # Network for tools that declare the `network` permission
    # (app/security/egress.py): hosts (comma-separated; `*`, exact names
    # or `*.example.com`), ports, and whether private ranges are allowed.
    # An org's tool policy can narrow the hosts further, never widen them.
    tool_egress_allowed_hosts: str = "*"
    tool_egress_allowed_ports: str = "443"
    tool_egress_allow_private_networks: bool = False

    # Phase 5: standard security headers on every API response
    # (app/security/headers.py). HSTS is only sent when this is set,
    # since it only makes sense behind HTTPS.
    security_headers: bool = True
    hsts_max_age_seconds: int = 0

    # The one org — created once via deploy/seed_admin_org.py for the
    # person named in SWARMFORGE_UNLIMITED_ORG_USER_EMAIL below — that
    # gets the platform's own keys for the free-tier connectors
    # (Qwen/GLM/OpenRouter) instead of needing to bring its own. Every
    # other org must BYOK for those providers the same as any other
    # vendor (see app/providers). Unset means no org gets platform keys.
    unlimited_org_id: str | None = None
    platform_api_keys: dict[str, str] = {}

    # The org that runs this deployment (the seed org,
    # deploy/seed_admin_org.py). The `system_admin` role (deployment and
    # system settings: app/api/auth.py's require_system_admin) counts only
    # when it was granted in this org. Unset: SWARMFORGE_UNLIMITED_ORG_ID
    # stands in; with neither set, the role counts from any org (a dev
    # stack without a seed), and the API logs a warning at startup.
    platform_org_id: str | None = None

    # Where a system admin opens the operations tools (shown at
    # /admin/deployment and returned by GET /v1/deployment/settings).
    # Both sign in with the same Zitadel login (docs/deployment/sso.md).
    grafana_url: str | None = None
    temporal_ui_url: str | None = None

    # The system admin API (`/v1/admin/*`, app/api/routers/admin.py;
    # docs/deployment/admin-api.md). Each part works once its credential
    # is configured and answers 501 until then.
    #
    # Zitadel's instance settings (sign-in methods, identity providers,
    # the mail server): a token of the Zitadel service account
    # `swarmforge-admin-api` (instance role IAM_OWNER), read from this
    # file on every call (deploy/ensure_members_account.py --account
    # admin). Who is a system admin is managed with the member-management
    # token above (IAM_USER_MANAGER is enough for role grants).
    zitadel_admin_token_path: str | None = None
    # The "SwarmForge System" project (deploy/ensure_system_access.py):
    # granting system_admin through the API grants it there too, so the
    # new system admin reaches Grafana and the Temporal UI at once.
    system_project_id: str | None = None
    # How often the API itself re-checks that the system project's grants
    # match who holds system_admin (a grant made in Zitadel's own console
    # reaches the tools within this time). 0 turns the check off.
    system_admin_sync_seconds: int = 300
    # Personal API keys (app/api/api_key_owners.py): how long a check of
    # a key's owner in Zitadel (still there, still active, role in the
    # key's org) is reused before asking again. A role lowered or a user
    # deactivated in Zitadel stops their keys within this time. 0 asks
    # on every request.
    api_key_owner_check_seconds: int = 60
    # How often the API looks at keys nobody has used for
    # `api_key_idle_hours` and revokes those whose owner Zitadel no
    # longer allows (a key in use is checked on every request anyway).
    # 0 turns the sweep off.
    api_key_sweep_minutes: int = 60
    api_key_idle_hours: int = 72
    # Grafana, reached from inside the deployment (http://grafana:3000),
    # with the token of a Grafana service account with the Admin role
    # (deploy/ensure_grafana_access.py), read from this file on every call.
    grafana_api_url: str | None = None
    grafana_token_path: str | None = None
    # Whether Grafana itself can send email (its SMTP is set up): only
    # then can alerts go to an email address.
    grafana_email_enabled: bool = False
    # Where Grafana sends alerts for SwarmForge to email (app/api/alert_mail.py):
    # this API, as Grafana reaches it inside the deployment.
    alert_relay_url: str = "http://api:8000/v1/alerts/grafana"
    # The Temporal namespace runs live in.
    temporal_namespace: str = "default"

    # Requests per minute (token bucket, so short bursts up to this many
    # are fine) per org for authenticated /v1/* calls, and per endpoint
    # for inbound webhooks — see app/api/ratelimit.py. 0 turns one off.
    api_rate_limit_per_minute: int = 300
    webhook_rate_limit_per_minute: int = 60

    # GET /v1/runs/{id}/events (Server-Sent Events): how often an open
    # stream re-checks the run against Temporal, and how long it can go
    # without an event before sending a keep-alive comment so proxies
    # and load balancers don't close an idle connection.
    run_events_poll_seconds: float = 2.0
    run_events_heartbeat_seconds: float = 15.0
    # What a run's live events (app/durable/run_events.py) keep of each
    # step. "full": the model's text, tool arguments and tool results,
    # redacted and cut to `run_event_max_chars` per field, encrypted at
    # rest. "metadata": only who did what, when and how long it took —
    # names, outcomes and sizes, no content. Set on the worker.
    run_events_detail: str = "full"
    run_event_max_chars: int = 4000

    def trusted_issuers(self) -> list[str]:
        """Every issuer value this API accepts on a token's `iss`
        claim: `zitadel_issuer`, any `zitadel_extra_issuers`, and any
        domain added live via POST /v1/deployment/domains (persisted at
        `deployment_state_path`, read fresh each call — this is checked
        on every request, so it stays a plain file read, not a cache
        that needs invalidating).
        """
        extras = [v.strip() for v in self.zitadel_extra_issuers.split(",") if v.strip()]
        return [self.zitadel_issuer, *extras, *self._persisted_issuers()]

    def _persisted_issuers(self) -> list[str]:
        if not self.deployment_state_path:
            return []
        path = Path(self.deployment_state_path)
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return []
        return [str(v) for v in data.get("added_issuers", [])]

    def jwks_url(self) -> str:
        return self.zitadel_jwks_url or f"{self.zitadel_issuer}/oauth/v2/keys"

    def jwks_host_header(self) -> str | None:
        """The Host header to send when fetching the JWKS — only needed
        (non-None) when `zitadel_jwks_url` points somewhere other than
        `zitadel_issuer` itself, e.g. an internal docker-network address.
        """
        if self.zitadel_jwks_url is None:
            return None
        return urlsplit(self.zitadel_issuer).netloc

    def system_admin_org_id(self) -> str | None:
        """The org a `system_admin` grant must come from (None: any)."""
        return self.platform_org_id or self.unlimited_org_id or None

    def platform_api_key_for(self, org_id: str, provider: str) -> str | None:
        """Returns the platform's own key for `provider` (e.g.
        "qwencloud", "zai", "openrouter") if `org_id` is the designated
        unlimited org and a key for that provider is configured — else
        None, meaning the caller must bring their own.
        """
        if not self.unlimited_org_id or org_id != self.unlimited_org_id:
            return None
        return self.platform_api_keys.get(provider)


def get_settings() -> Settings:
    return Settings()
