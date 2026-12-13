"""Confluence (Atlassian Cloud) as a personal connection, via Atlassian's
OAuth 2.0 (3LO) authorization-code flow.

Every call goes through `https://api.atlassian.com/ex/confluence/{cloud_id}`
with the user's own access token, so the agent sees and edits exactly
what the user can in Confluence. Atlassian access tokens last about an
hour; `offline_access` gets a rotating refresh token that
app/integrations/service.py uses to keep the connection alive.

Updates are pulled, not pushed: Atlassian doesn't let an OAuth 2.0 (3LO)
app register Confluence webhooks, so `fetch_updates` asks Confluence
(CQL) for content the user watches, is mentioned in, or contributed to
that changed since the last pull.
"""

import html
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from app.integrations import http
from app.integrations.base import (
    READ_PERMISSIONS,
    WRITE_PERMISSIONS,
    ConnectedAccount,
    IncomingUpdate,
    IntegrationProvider,
    OAuthExchangeError,
    OAuthTokens,
    truncate,
)
from app.tools import ToolSpec

ATLASSIAN_AUTHORIZE_URL = "https://auth.atlassian.com/authorize"
ATLASSIAN_TOKEN_URL = "https://auth.atlassian.com/oauth/token"
ATLASSIAN_API_BASE = "https://api.atlassian.com"

SCOPES = (
    "read:confluence-content.all",
    "read:confluence-space.summary",
    "search:confluence",
    "write:confluence-content",
    "read:me",
    "offline_access",
)

_TAG_RE = re.compile(r"<[^>]+>")


def _tokens_from(body: dict, previous_refresh: str | None = None) -> OAuthTokens:
    if not body.get("access_token"):
        raise OAuthExchangeError("Atlassian didn't return an access token")
    expires_in = body.get("expires_in")
    expires_at = (
        datetime.now(timezone.utc) + timedelta(seconds=expires_in)
        if isinstance(expires_in, int)
        else None
    )
    return OAuthTokens(
        access_token=body["access_token"],
        refresh_token=body.get("refresh_token") or previous_refresh,
        expires_at=expires_at,
        scopes=tuple((body.get("scope") or "").split()),
    )


def _storage_body(text: str) -> str:
    """Plain text becomes simple paragraphs; anything that already looks
    like Confluence storage format (XHTML) is passed through."""
    if text.lstrip().startswith("<"):
        return text
    return "".join(f"<p>{html.escape(line)}</p>" for line in text.splitlines() if line.strip())


def _cql_text(query: str) -> str:
    return 'text ~ "' + query.replace("\\", "\\\\").replace('"', '\\"') + '"'


class ConfluenceProvider(IntegrationProvider):
    name = "confluence"
    display_name = "Confluence"
    tool_names = (
        "confluence_search",
        "confluence_get_page",
        "confluence_create_page",
        "confluence_update_page",
        "confluence_list_spaces",
    )
    supports_sync = True

    def is_configured(self) -> bool:
        return bool(self.settings.atlassian_client_id and self.settings.atlassian_client_secret)

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        self._require_configured()
        query = urlencode(
            {
                "audience": "api.atlassian.com",
                "client_id": self.settings.atlassian_client_id,
                "scope": " ".join(SCOPES),
                "redirect_uri": redirect_uri,
                "state": state,
                "response_type": "code",
                "prompt": "consent",
            }
        )
        return f"{ATLASSIAN_AUTHORIZE_URL}?{query}"

    async def _token_request(self, payload: dict) -> dict:
        self._require_configured()
        async with http.async_client() as client:
            response = await client.post(
                ATLASSIAN_TOKEN_URL,
                json={
                    **payload,
                    "client_id": self.settings.atlassian_client_id,
                    "client_secret": self.settings.atlassian_client_secret,
                },
            )
        if response.status_code != 200:
            raise OAuthExchangeError(f"Atlassian answered HTTP {response.status_code}")
        return response.json()

    async def exchange_code(
        self, code: str, redirect_uri: str
    ) -> tuple[OAuthTokens, ConnectedAccount]:
        tokens = _tokens_from(
            await self._token_request(
                {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri}
            )
        )
        headers = {"Authorization": f"Bearer {tokens.access_token}", "Accept": "application/json"}
        async with http.async_client() as client:
            resources_resp = await client.get(
                f"{ATLASSIAN_API_BASE}/oauth/token/accessible-resources", headers=headers
            )
            me_resp = await client.get(f"{ATLASSIAN_API_BASE}/me", headers=headers)
        if resources_resp.status_code != 200 or me_resp.status_code != 200:
            raise OAuthExchangeError("couldn't read the Atlassian account after sign-in")

        sites = [
            r
            for r in resources_resp.json()
            if any("confluence" in scope for scope in r.get("scopes", []))
        ]
        if not sites:
            raise OAuthExchangeError("this Atlassian account has no Confluence site")
        # One site per connection for now; the rest are kept so a later
        # version can let the user pick.
        site = sites[0]
        me = me_resp.json()
        account = ConnectedAccount(
            account_id=me.get("account_id", ""),
            account_name=f"{me.get('name') or me.get('email') or 'Atlassian'} @ {site.get('name')}",
            config={
                "cloud_id": site["id"],
                "site_url": site.get("url"),
                "site_name": site.get("name"),
                "other_sites": [{"cloud_id": s["id"], "site_url": s.get("url")} for s in sites[1:]],
            },
        )
        return tokens, account

    async def refresh(self, refresh_token: str) -> OAuthTokens:
        body = await self._token_request(
            {"grant_type": "refresh_token", "refresh_token": refresh_token}
        )
        return _tokens_from(body, previous_refresh=refresh_token)

    def _base(self, account: ConnectedAccount) -> str:
        return f"{ATLASSIAN_API_BASE}/ex/confluence/{account.config['cloud_id']}/wiki"

    def build_tools(self, access_token: str, account: ConnectedAccount) -> list[ToolSpec]:
        base = self._base(account)
        headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}

        def call(method: str, path: str, **kwargs: object) -> dict:
            with http.sync_client() as client:
                response = client.request(method, f"{base}{path}", headers=headers, **kwargs)  # type: ignore[arg-type]
            response.raise_for_status()
            return response.json()

        def search(args: dict) -> str:
            cql = args.get("cql") or _cql_text(args["query"])
            body = call(
                "GET",
                "/rest/api/search",
                params={"cql": cql, "limit": min(int(args.get("limit", 10)), 50)},
            )
            results = [
                {
                    "id": (r.get("content") or {}).get("id"),
                    "type": (r.get("content") or {}).get("type"),
                    "title": r.get("title") or (r.get("content") or {}).get("title"),
                    "excerpt": _TAG_RE.sub("", r.get("excerpt") or ""),
                    "url": r.get("url"),
                    "last_modified": r.get("lastModified"),
                }
                for r in body.get("results", [])
            ]
            return truncate(json.dumps(results))

        def get_page(args: dict) -> str:
            body = call(
                "GET",
                f"/rest/api/content/{args['page_id']}",
                params={"expand": "body.storage,version,space"},
            )
            storage = ((body.get("body") or {}).get("storage") or {}).get("value", "")
            return truncate(
                json.dumps(
                    {
                        "id": body.get("id"),
                        "title": body.get("title"),
                        "space": (body.get("space") or {}).get("key"),
                        "version": (body.get("version") or {}).get("number"),
                        "text": html.unescape(_TAG_RE.sub(" ", storage)).strip(),
                    }
                )
            )

        def create_page(args: dict) -> str:
            payload: dict = {
                "type": "page",
                "title": args["title"],
                "space": {"key": args["space_key"]},
                "body": {
                    "storage": {"value": _storage_body(args["body"]), "representation": "storage"}
                },
            }
            if args.get("parent_id"):
                payload["ancestors"] = [{"id": args["parent_id"]}]
            body = call("POST", "/rest/api/content", json=payload)
            return json.dumps({"id": body.get("id"), "title": body.get("title")})

        def update_page(args: dict) -> str:
            current = call(
                "GET", f"/rest/api/content/{args['page_id']}", params={"expand": "version"}
            )
            payload = {
                "id": args["page_id"],
                "type": "page",
                "title": args.get("title") or current.get("title"),
                "version": {"number": int((current.get("version") or {}).get("number", 0)) + 1},
                "body": {
                    "storage": {"value": _storage_body(args["body"]), "representation": "storage"}
                },
            }
            body = call("PUT", f"/rest/api/content/{args['page_id']}", json=payload)
            return json.dumps(
                {"id": body.get("id"), "version": (body.get("version") or {}).get("number")}
            )

        def list_spaces(args: dict) -> str:
            body = call(
                "GET", "/rest/api/space", params={"limit": min(int(args.get("limit", 25)), 100)}
            )
            spaces = [{"key": s.get("key"), "name": s.get("name")} for s in body.get("results", [])]
            return truncate(json.dumps(spaces))

        site = account.config.get("site_name") or "Confluence"
        page_body = {
            "type": "string",
            "description": "Page content: plain text, or Confluence storage format (XHTML)",
        }
        return [
            ToolSpec(
                name="confluence_search",
                description=(
                    f"Search {site} as the user. Pass `query` for a text search, or `cql` "
                    "for a raw CQL query."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "cql": {"type": "string"},
                        "limit": {"type": "integer", "maximum": 50},
                    },
                },
                handler=search,
                permissions=READ_PERMISSIONS,
            ),
            ToolSpec(
                name="confluence_get_page",
                description="Read one Confluence page's title and text by id.",
                parameters={
                    "type": "object",
                    "properties": {"page_id": {"type": "string"}},
                    "required": ["page_id"],
                },
                handler=get_page,
                permissions=READ_PERMISSIONS,
            ),
            ToolSpec(
                name="confluence_create_page",
                description="Create a Confluence page as the user in a space.",
                parameters={
                    "type": "object",
                    "properties": {
                        "space_key": {"type": "string"},
                        "title": {"type": "string"},
                        "body": page_body,
                        "parent_id": {"type": "string"},
                    },
                    "required": ["space_key", "title", "body"],
                },
                handler=create_page,
                permissions=WRITE_PERMISSIONS,
            ),
            ToolSpec(
                name="confluence_update_page",
                description="Replace a Confluence page's content (and optionally its title).",
                parameters={
                    "type": "object",
                    "properties": {
                        "page_id": {"type": "string"},
                        "title": {"type": "string"},
                        "body": page_body,
                    },
                    "required": ["page_id", "body"],
                },
                handler=update_page,
                permissions=WRITE_PERMISSIONS,
            ),
            ToolSpec(
                name="confluence_list_spaces",
                description="List the Confluence spaces the user can see.",
                parameters={
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "maximum": 100}},
                },
                handler=list_spaces,
                permissions=READ_PERMISSIONS,
            ),
        ]

    async def fetch_updates(
        self, access_token: str, account: ConnectedAccount, since: datetime | None
    ) -> list[IncomingUpdate]:
        since = since or datetime.now(timezone.utc) - timedelta(days=1)
        cql = (
            "(watcher = currentUser() OR mention = currentUser() OR "
            "contributor = currentUser()) AND lastmodified >= "
            f'"{since.astimezone(timezone.utc):%Y-%m-%d %H:%M}" ORDER BY lastmodified DESC'
        )
        async with http.async_client() as client:
            response = await client.get(
                f"{self._base(account)}/rest/api/search",
                headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
                params={"cql": cql, "limit": 50, "expand": "content.version"},
            )
        response.raise_for_status()
        updates = []
        for result in response.json().get("results", []):
            content = result.get("content") or {}
            if not content.get("id"):
                continue
            version = (content.get("version") or {}).get("number")
            title = result.get("title") or content.get("title") or ""
            updates.append(
                IncomingUpdate(
                    external_id=f"{content['id']}:{version or result.get('lastModified')}",
                    event_type=f"{content.get('type', 'content')}.updated",
                    summary=f"{title} was updated",
                    payload={
                        "id": content["id"],
                        "title": title,
                        "url": result.get("url"),
                        "version": version,
                        "last_modified": result.get("lastModified"),
                    },
                )
            )
        return updates
