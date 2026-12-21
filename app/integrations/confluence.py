"""Confluence (Atlassian Cloud) as a personal connection, via Atlassian's
OAuth 2.0 (3LO) authorization-code flow.

Every call goes through `https://api.atlassian.com/ex/confluence/{cloud_id}`
with the user's own access token, so the agent sees and edits exactly
what the user can in Confluence. Pages, spaces and comments use the v2
REST API (`/wiki/api/v2`), whose endpoints take only Atlassian's granular
scopes; Atlassian removed the v1 ones (`/wiki/rest/api/space` answers
410, `/wiki/rest/api/content/{id}` refuses classic scopes). Search stays
on v1 CQL (`/wiki/rest/api/search`), still current with the classic
`search:confluence`. Atlassian access tokens last about an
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
from urllib.parse import parse_qs, urlencode, urlsplit

from app.integrations import http, jira, workspace
from app.integrations.base import (
    READ_PERMISSIONS,
    WRITE_PERMISSIONS,
    CollabTool,
    ConnectedAccount,
    IncomingUpdate,
    IntegrationProvider,
    OAuthExchangeError,
    OAuthTokens,
    truncate,
)
from app.integrations.jira import JIRA_SCOPES, JSM_SCOPES
from app.integrations.markup import html_to_markdown, text_to_html_paragraphs
from app.integrations.workspace import (
    ActionResult,
    ActionSpec,
    CollectionSpec,
    Comment,
    FieldSpec,
    Item,
    ItemDetail,
    Listing,
    WorkspaceError,
    WorkspaceSpec,
    require,
)
from app.tools import ToolSpec

ATLASSIAN_AUTHORIZE_URL = "https://auth.atlassian.com/authorize"
ATLASSIAN_TOKEN_URL = "https://auth.atlassian.com/oauth/token"
ATLASSIAN_API_BASE = "https://api.atlassian.com"

# What each call needs, from Atlassian's OpenAPI specs: v2 pages
# `read:page:confluence` / `write:page:confluence`, v2 spaces
# `read:space:confluence`, v2 footer comments `read:comment:confluence` /
# `write:comment:confluence`, v2 users-bulk `read:user:confluence`, and
# v1 CQL search the classic `search:confluence`.
_SEARCH = "search:confluence"
_READ = "read:page:confluence"
_SPACES = "read:space:confluence"
_COMMENTS = "read:comment:confluence"
_WRITE = "write:page:confluence"
_COMMENT = "write:comment:confluence"
_USERS = "read:user:confluence"
CONFLUENCE_ONLY = (_SEARCH, _READ, _SPACES, _COMMENTS, _WRITE, _COMMENT, _USERS)
SCOPES = (*CONFLUENCE_ONLY, "read:me", "offline_access")
COMMON_SCOPES = ("read:me", "offline_access")
PRODUCT_SCOPES: dict[str, tuple[str, ...]] = {
    "confluence": CONFLUENCE_ONLY,
    "jira": JIRA_SCOPES,
    "jsm": JSM_SCOPES,
}
PRODUCT_NAMES = {"confluence": "Confluence", "jira": "Jira", "jsm": "Jira Service Management"}


def scopes_for(products: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Every permission the one Atlassian sign-in asks for: each chosen
    product's, then the person's identity and a refresh token."""
    out: list[str] = []
    for product in products:
        out.extend(PRODUCT_SCOPES.get(product, ()))
    return (*out, *COMMON_SCOPES)


def site_products(scopes: list[str]) -> list[str]:
    """Which products an Atlassian site was granted, from its scopes."""
    found = []
    if any("confluence" in s for s in scopes):
        found.append("confluence")
    if any("jira" in s for s in scopes):
        found.append("jira")
    if any("servicedesk" in s for s in scopes):
        found.append("jsm")
    return found


def products_of(account: ConnectedAccount) -> list[str]:
    """The products the connection's site has; a connection made before
    Jira was added has only Confluence."""
    products = account.config.get("products")
    return list(products) if isinstance(products, list) else ["confluence"]


def for_site(account: ConnectedAccount, allowed: list[str] | None) -> ConnectedAccount | None:
    """The connection as it should be used when an org allows only some
    Atlassian sites (`allowed`: site addresses): its own site if allowed,
    else another allowed site the same sign-in reaches, else None."""
    if not allowed:
        return account
    wanted = {a.rstrip("/").lower() for a in allowed}
    if str(account.config.get("site_url") or "").rstrip("/").lower() in wanted:
        return account
    for site in account.config.get("sites") or []:
        if str(site.get("site_url") or "").rstrip("/").lower() in wanted:
            config = {
                **account.config,
                "cloud_id": site["cloud_id"],
                "site_url": site.get("site_url"),
                "site_name": site.get("site_name"),
                "products": site.get("products") or [],
            }
            return ConnectedAccount(account.account_id, account.account_name, config)
    return None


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


def _cql_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _cql_text(query: str) -> str:
    return "text ~ " + _cql_quote(query)


def _next_cursor(body: dict) -> str | None:
    """The v2 API's next page: the `cursor` in `_links.next`."""
    link = (body.get("_links") or {}).get("next")
    if not link:
        return None
    found = parse_qs(urlsplit(str(link)).query).get("cursor")
    return found[0] if found else None


def _storage(value: str) -> dict:
    return {"representation": "storage", "value": value}


_PAGE_SIZE = 25
_TEXT = FieldSpec("text", ("טקסט", "Text"), kind="textarea", required=True)

WORKSPACE = WorkspaceSpec(
    layout="docs",
    collections=(
        CollectionSpec(
            "recent",
            ("עודכנו לאחרונה", "Recently updated"),
            icon="clock",
            searchable=True,
            needs=(_SEARCH,),
        ),
        CollectionSpec("spaces", ("מרחבים", "Spaces"), icon="building", needs=(_SPACES,)),
        CollectionSpec(
            "pages", ("דפים", "Pages"), icon="list", searchable=True, needs=(_SEARCH,), hidden=True
        ),
    ),
    actions=(
        ActionSpec(
            "create_page",
            ("דף חדש", "New page"),
            on="collection",
            applies_to=("recent", "spaces", "pages"),
            needs=(_SPACES, _WRITE),
            fields=(
                FieldSpec(
                    "space",
                    ("מרחב", "Space"),
                    kind="select",
                    required=True,
                    options_from="spaces",
                    from_parent=True,
                ),
                FieldSpec("title", ("כותרת", "Title"), required=True),
                FieldSpec("body", ("תוכן", "Content"), kind="textarea", required=True),
            ),
        ),
        ActionSpec(
            "append",
            ("הוספה בסוף הדף", "Add to the end"),
            on="item",
            applies_to=("page",),
            needs=(_READ, _WRITE),
            fields=(_TEXT,),
        ),
        ActionSpec(
            "comment",
            ("תגובה", "Comment"),
            on="item",
            applies_to=("page",),
            needs=(_COMMENT,),
            fields=(_TEXT,),
        ),
    ),
)


class ConfluenceProvider(IntegrationProvider):
    """The person's Atlassian connection. Its name stays "confluence"
    (the connections and the redirect address registered before Jira was
    added use it); it serves every Atlassian product a system admin
    turned on (`atlassian_products`): Confluence, Jira, Jira Service
    Management."""

    name = "confluence"
    display_name = "Atlassian"
    vendor = "Atlassian"
    tool_names = (
        "confluence_search",
        "confluence_get_page",
        "confluence_create_page",
        "confluence_update_page",
        "confluence_list_spaces",
        *jira.TOOL_NAMES,
    )
    supports_sync = True
    workspace = WORKSPACE

    def is_configured(self) -> bool:
        return bool(self.settings.atlassian_client_id and self.settings.atlassian_client_secret)

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        self._require_configured()
        query = urlencode(
            {
                "audience": "api.atlassian.com",
                "client_id": self.settings.atlassian_client_id,
                "scope": " ".join(scopes_for(self.settings.atlassian_products)),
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

        wanted = set(self.settings.atlassian_products)
        sites = []
        for r in resources_resp.json():
            products = [p for p in site_products(r.get("scopes", [])) if p in wanted]
            if products and r.get("id"):
                sites.append(
                    {
                        "cloud_id": r["id"],
                        "site_url": r.get("url"),
                        "site_name": r.get("name"),
                        "products": products,
                    }
                )
        if not sites:
            names = ", ".join(PRODUCT_NAMES[p] for p in self.settings.atlassian_products)
            raise OAuthExchangeError(f"this Atlassian account has no site with {names}")
        # The site with the most of the chosen products is the one used;
        # all of them are kept, for an org that allows only some sites.
        site = max(sites, key=lambda s: len(s["products"]))
        me = me_resp.json()
        who = me.get("name") or me.get("email") or "Atlassian"
        account = ConnectedAccount(
            account_id=me.get("account_id", ""),
            account_name=f"{who} @ {site['site_name']}",
            config={**site, "sites": sites},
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
        products = products_of(account)
        tools = self._confluence_tools(access_token, account) if "confluence" in products else []
        if "jira" in products:
            tools += jira.build_tools(access_token, account)
        return tools

    def collab_tools(self) -> list[CollabTool]:
        products = self.settings.atlassian_products
        tools = []
        if "confluence" in products:
            tools.append(
                CollabTool(
                    "confluence", "Confluence", self.name, "Atlassian", WORKSPACE, self, self
                )
            )
        if "jira" in products or "jsm" in products:
            tools.append(
                CollabTool(
                    "jira",
                    "Jira",
                    self.name,
                    "Atlassian",
                    jira.WORKSPACE,
                    self,
                    jira.JiraWorkspace(),
                )
            )
        return tools

    def tool_available(self, tool_id: str, account: ConnectedAccount) -> bool:
        products = products_of(account)
        if tool_id == "jira":
            return "jira" in products or "jsm" in products
        return tool_id in products

    def _confluence_tools(self, access_token: str, account: ConnectedAccount) -> list[ToolSpec]:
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
                "GET", f"/api/v2/pages/{args['page_id']}", params={"body-format": "storage"}
            )
            storage = ((body.get("body") or {}).get("storage") or {}).get("value", "")
            return truncate(
                json.dumps(
                    {
                        "id": body.get("id"),
                        "title": body.get("title"),
                        "space_id": body.get("spaceId"),
                        "version": (body.get("version") or {}).get("number"),
                        "text": html.unescape(_TAG_RE.sub(" ", storage)).strip(),
                    }
                )
            )

        def space_id(key: str) -> str:
            found = call("GET", "/api/v2/spaces", params={"keys": key, "limit": 1})
            results = found.get("results") or []
            if not results or not results[0].get("id"):
                raise ValueError(f"no Confluence space with the key {key!r}")
            return str(results[0]["id"])

        def create_page(args: dict) -> str:
            payload: dict = {
                "spaceId": space_id(args["space_key"]),
                "status": "current",
                "title": args["title"],
                "body": _storage(_storage_body(args["body"])),
            }
            if args.get("parent_id"):
                payload["parentId"] = str(args["parent_id"])
            body = call("POST", "/api/v2/pages", json=payload)
            return json.dumps({"id": body.get("id"), "title": body.get("title")})

        def update_page(args: dict) -> str:
            current = call("GET", f"/api/v2/pages/{args['page_id']}")
            payload = {
                "id": str(args["page_id"]),
                "status": "current",
                "title": args.get("title") or current.get("title"),
                "version": {"number": int((current.get("version") or {}).get("number", 0)) + 1},
                "body": _storage(_storage_body(args["body"])),
            }
            body = call("PUT", f"/api/v2/pages/{args['page_id']}", json=payload)
            return json.dumps(
                {"id": body.get("id"), "version": (body.get("version") or {}).get("number")}
            )

        def list_spaces(args: dict) -> str:
            body = call(
                "GET", "/api/v2/spaces", params={"limit": min(int(args.get("limit", 25)), 100)}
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
        products = products_of(account)
        updates: list[IncomingUpdate] = []
        if "confluence" in products:
            updates += await self._confluence_updates(access_token, account, since)
        if "jira" in products:
            updates += await jira.fetch_updates(access_token, account, since)
        return updates

    async def _confluence_updates(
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

    # --- the "Collaboration tools" area ------------------------------------

    def _web_base(self, account: ConnectedAccount, body: dict | None = None) -> str:
        base = ((body or {}).get("_links") or {}).get("base")
        if base:
            return str(base).rstrip("/")
        return f"{str(account.config.get('site_url') or '').rstrip('/')}/wiki"

    async def _call(self, token: str, account: ConnectedAccount, method: str, path: str, **kw):  # type: ignore[no-untyped-def]
        return await workspace.call(
            "Confluence", method, f"{self._base(account)}{path}", token, **kw
        )

    async def list_items(
        self,
        access_token: str,
        account: ConnectedAccount,
        collection: str,
        parent: str | None,
        query: str | None,
        cursor: str | None,
    ) -> Listing:
        if collection == "spaces":
            params: dict = {"limit": _PAGE_SIZE, "status": "current"}
            if cursor:
                params["cursor"] = cursor
            body = await self._call(access_token, account, "GET", "/api/v2/spaces", params=params)
            web = self._web_base(account, body)
            results = body.get("results") or []
            items = [
                Item(
                    id=str(s.get("key")),
                    title=str(s.get("name") or s.get("key")),
                    kind="space",
                    subtitle=("Personal" if s.get("type") == "personal" else str(s.get("key"))),
                    url=f"{web}{(s.get('_links') or {}).get('webui', '')}",
                    opens="pages",
                )
                for s in results
                if s.get("key")
            ]
            return Listing(items, _next_cursor(body))

        start = int(cursor) if cursor and cursor.isdigit() else 0
        clauses = ["type in (page, blogpost)"]
        if collection == "pages":
            if not parent:
                raise WorkspaceError(400, "pick a space first")
            clauses.append(f"space = {_cql_quote(parent)}")
        elif collection != "recent":
            raise WorkspaceError(404, f"no collection {collection!r}")
        if query:
            clauses.append(_cql_text(query))
        elif collection == "recent":
            clauses.append(
                "(contributor = currentUser() OR watcher = currentUser() "
                "OR mention = currentUser())"
            )
        cql = " AND ".join(clauses) + " ORDER BY lastmodified DESC"
        body = await self._call(
            access_token,
            account,
            "GET",
            "/rest/api/search",
            params={"cql": cql, "limit": _PAGE_SIZE, "start": start},
        )
        web = self._web_base(account, body)
        results = body.get("results") or []
        items = []
        for r in results:
            content = r.get("content") or {}
            if not content.get("id"):
                continue
            excerpt = html.unescape(_TAG_RE.sub("", r.get("excerpt") or "")).strip()
            space = (r.get("resultGlobalContainer") or {}).get("title")
            items.append(
                Item(
                    id=str(content["id"]),
                    title=str(r.get("title") or content.get("title") or ""),
                    kind="page",
                    subtitle=" · ".join(p for p in (space, excerpt[:140]) if p) or None,
                    url=f"{web}{r.get('url', '')}" if r.get("url") else None,
                    updated_at=r.get("lastModified"),
                )
            )
        total = body.get("totalSize")
        more = (
            start + len(results) < total
            if isinstance(total, int)
            else bool((body.get("_links") or {}).get("next"))
        )
        return Listing(items, str(start + len(results)) if more and results else None)

    async def _names(
        self, access_token: str, account: ConnectedAccount, account_ids: list[str]
    ) -> dict[str, str]:
        """Display names for Atlassian account ids; empty if Confluence
        won't say (a connection without `read:user:confluence`)."""
        ids = sorted({i for i in account_ids if i})
        if not ids:
            return {}
        try:
            body = await self._call(
                access_token, account, "POST", "/api/v2/users-bulk", json={"accountIds": ids}
            )
        except WorkspaceError:
            return {}
        return {
            str(u.get("accountId")): str(u.get("displayName") or u.get("publicName") or "")
            for u in body.get("results") or []
            if u.get("accountId")
        }

    async def _space_name(
        self, access_token: str, account: ConnectedAccount, space_id: str | None
    ) -> str:
        if not space_id:
            return ""
        try:
            space = await self._call(access_token, account, "GET", f"/api/v2/spaces/{space_id}")
        except WorkspaceError:
            return ""
        return str(space.get("name") or space.get("key") or "")

    async def get_item(
        self, access_token: str, account: ConnectedAccount, kind: str, item_id: str
    ) -> ItemDetail:
        if kind != "page" or not item_id.isdigit():
            raise WorkspaceError(404, "no such page")
        body = await self._call(
            access_token,
            account,
            "GET",
            f"/api/v2/pages/{item_id}",
            params={"body-format": "view"},
        )
        web = self._web_base(account, body)
        version = body.get("version") or {}
        try:
            comments_body = await self._call(
                access_token,
                account,
                "GET",
                f"/api/v2/pages/{item_id}/footer-comments",
                params={"body-format": "storage", "limit": 50},
            )
        except WorkspaceError as exc:
            # The page itself was readable: a connection made before
            # comments were asked for still shows it, without comments.
            if exc.status not in (403, 409):
                raise
            comments_body = {}
        raw_comments = comments_body.get("results") or []
        names = await self._names(
            access_token,
            account,
            [str(body.get("authorId") or ""), str(version.get("authorId") or "")]
            + [str((c.get("version") or {}).get("authorId") or "") for c in raw_comments],
        )
        facts = [
            ("space", await self._space_name(access_token, account, body.get("spaceId"))),
            ("version", str(version.get("number") or "")),
            ("created_by", names.get(str(body.get("authorId") or ""), "")),
            ("updated_by", names.get(str(version.get("authorId") or ""), "")),
            ("updated_at", str(version.get("createdAt") or "")),
        ]
        comments = [
            Comment(
                id=str(c.get("id")),
                author=names.get(str((c.get("version") or {}).get("authorId") or ""), ""),
                at=(c.get("version") or {}).get("createdAt"),
                body=html_to_markdown(((c.get("body") or {}).get("storage") or {}).get("value")),
            )
            for c in raw_comments
        ]
        return ItemDetail(
            id=str(body.get("id") or item_id),
            kind="page",
            title=str(body.get("title") or ""),
            body=html_to_markdown(((body.get("body") or {}).get("view") or {}).get("value")),
            url=f"{web}{(body.get('_links') or {}).get('webui', '')}",
            facts=[(k, v) for k, v in facts if v],
            comments=comments,
        )

    async def run_action(
        self,
        access_token: str,
        account: ConnectedAccount,
        action: str,
        target: str | None,
        values: dict,
    ) -> ActionResult:
        if action == "create_page":
            space = str(values.get("space") or target or "").strip()
            if not space:
                raise WorkspaceError(400, "'space' is required")
            title, text = require(values, "title", "body")
            found = await self._call(
                access_token, account, "GET", "/api/v2/spaces", params={"keys": space, "limit": 1}
            )
            results = found.get("results") or []
            if not results or not results[0].get("id"):
                raise WorkspaceError(404, f"Confluence has no space {space!r} visible to you")
            body = await self._call(
                access_token,
                account,
                "POST",
                "/api/v2/pages",
                json={
                    "spaceId": str(results[0]["id"]),
                    "status": "current",
                    "title": title,
                    "body": _storage(text_to_html_paragraphs(text)),
                },
            )
            return ActionResult(
                ("הדף נוצר.", "The page was created."),
                item_id=str(body.get("id")),
                item_kind="page",
                url=f"{self._web_base(account, body)}{(body.get('_links') or {}).get('webui', '')}",
            )
        if not target or not target.isdigit():
            raise WorkspaceError(400, "pick a page first")
        (text,) = require(values, "text")
        if action == "append":
            current = await self._call(
                access_token,
                account,
                "GET",
                f"/api/v2/pages/{target}",
                params={"body-format": "storage"},
            )
            storage = ((current.get("body") or {}).get("storage") or {}).get("value", "")
            await self._call(
                access_token,
                account,
                "PUT",
                f"/api/v2/pages/{target}",
                json={
                    "id": target,
                    "status": current.get("status") or "current",
                    "title": current.get("title"),
                    "version": {"number": int((current.get("version") or {}).get("number", 0)) + 1},
                    "body": _storage(storage + text_to_html_paragraphs(text)),
                },
            )
            return ActionResult(
                ("הטקסט נוסף בסוף הדף.", "The text was added to the end of the page."),
                item_id=target,
                item_kind="page",
            )
        if action == "comment":
            await self._call(
                access_token,
                account,
                "POST",
                "/api/v2/footer-comments",
                json={"pageId": target, "body": _storage(text_to_html_paragraphs(text))},
            )
            return ActionResult(
                ("התגובה נוספה.", "The comment was added."), item_id=target, item_kind="page"
            )
        raise WorkspaceError(404, f"no action {action!r}")

    def update_target(self, event_type: str, payload: dict) -> tuple[str, str, str] | None:
        if payload.get("product") == "jira":
            key = payload.get("key")
            return ("jira", "issue", str(key)) if key else None
        page = payload.get("id")
        return ("confluence", "page", str(page)) if page else None

    async def home_url(self, access_token: str, account: ConnectedAccount) -> str | None:
        """The user's personal space when they have one, else their
        Confluence home page."""
        site = str(account.config.get("site_url") or "").rstrip("/")
        if account.account_id:
            try:
                users = await self._call(
                    access_token,
                    account,
                    "POST",
                    "/api/v2/users-bulk",
                    json={"accountIds": [account.account_id]},
                )
                personal = next(
                    (u.get("personalSpaceId") for u in users.get("results") or []), None
                )
                space = (
                    await self._call(access_token, account, "GET", f"/api/v2/spaces/{personal}")
                    if personal
                    else None
                )
            except WorkspaceError:
                space = None
            webui = ((space or {}).get("_links") or {}).get("webui")
            if webui:
                return f"{self._web_base(account, space)}{webui}"
        return f"{site}/wiki/home" if site else None
