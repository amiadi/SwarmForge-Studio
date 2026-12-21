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

import httpx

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

SCOPES = (
    "read:confluence-content.all",
    "read:confluence-space.summary",
    "search:confluence",
    "write:confluence-content",
    "read:me",
    "offline_access",
)
CONFLUENCE_ONLY = SCOPES[:4]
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


# One cheap read per product, to see that it works on a site for this person.
_PROBES = {
    "confluence": "/ex/confluence/{id}/wiki/rest/api/space?limit=1",
    "jira": "/ex/jira/{id}/rest/api/3/myself",
    "jsm": "/ex/jira/{id}/rest/servicedeskapi/request?limit=1",
}


def _said(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:200].strip()
    if isinstance(body, dict):
        for key in ("message", "error_description", "error", "errorMessage"):
            if isinstance(body.get(key), str) and body[key]:
                return str(body[key])[:200]
        if isinstance(body.get("errorMessages"), list) and body["errorMessages"]:
            return "; ".join(str(m) for m in body["errorMessages"])[:200]
    return ""


async def _probe(
    client: httpx.AsyncClient, headers: dict[str, str], cloud_id: str, product: str
) -> tuple[bool | None, str]:
    """True: the product answers on the site; False: it refuses or isn't
    there (with Atlassian's reason); None: couldn't tell (kept)."""
    try:
        response = await client.get(
            ATLASSIAN_API_BASE + _PROBES[product].format(id=cloud_id), headers=headers
        )
    except httpx.HTTPError:
        return None, ""
    if response.status_code == 200:
        return True, ""
    if response.status_code in (401, 403, 404):
        said = _said(response)
        return False, f"HTTP {response.status_code}" + (f" {said}" if said else "")
    return None, ""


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


_READ = "read:confluence-content.all"
_SEARCH = "search:confluence"
_SPACES = "read:confluence-space.summary"
_WRITE = "write:confluence-content"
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
            needs=(_WRITE,),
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
            needs=(_WRITE,),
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
            said = _said(response)
            raise OAuthExchangeError(
                f"Atlassian answered HTTP {response.status_code}" + (f": {said}" if said else "")
            )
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
        refused: list[str] = []
        seen: set[str] = set()
        async with http.async_client() as client:
            for r in resources_resp.json():
                cloud_id = r.get("id")
                granted = [p for p in site_products(r.get("scopes", [])) if p in wanted]
                if not cloud_id or cloud_id in seen or not granted:
                    continue
                seen.add(cloud_id)
                # The scopes say what was granted, not what works: ask each
                # product once, so the connection never points at a site
                # where the person can't use it (no access, missing scope).
                products = []
                for product in granted:
                    works, why = await _probe(client, headers, cloud_id, product)
                    if works is False:
                        refused.append(f"{PRODUCT_NAMES[product]} on {r.get('url')}: {why}")
                    else:
                        products.append(product)
                if products:
                    sites.append(
                        {
                            "cloud_id": cloud_id,
                            "site_url": r.get("url"),
                            "site_name": r.get("name"),
                            "products": products,
                        }
                    )
        if not sites:
            names = ", ".join(PRODUCT_NAMES[p] for p in self.settings.atlassian_products)
            if refused:
                raise OAuthExchangeError("Atlassian refused " + "; ".join(refused[:3]))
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
        start = int(cursor) if cursor and cursor.isdigit() else 0
        if collection == "spaces":
            body = await self._call(
                access_token,
                account,
                "GET",
                "/rest/api/space",
                params={"limit": _PAGE_SIZE, "start": start, "status": "current"},
            )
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
            more = bool((body.get("_links") or {}).get("next"))
            return Listing(items, str(start + len(results)) if more else None)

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

    async def get_item(
        self, access_token: str, account: ConnectedAccount, kind: str, item_id: str
    ) -> ItemDetail:
        if kind != "page" or not item_id.isdigit():
            raise WorkspaceError(404, "no such page")
        body = await self._call(
            access_token,
            account,
            "GET",
            f"/rest/api/content/{item_id}",
            params={"expand": "body.view,version,space,history.lastUpdated,history.createdBy"},
        )
        web = self._web_base(account, body)
        version = body.get("version") or {}
        history = body.get("history") or {}
        updated = history.get("lastUpdated") or {}
        facts = [
            ("space", str((body.get("space") or {}).get("name") or "")),
            ("version", str(version.get("number") or "")),
            ("created_by", str((history.get("createdBy") or {}).get("displayName") or "")),
            ("updated_by", str((updated.get("by") or {}).get("displayName") or "")),
            ("updated_at", str(updated.get("when") or version.get("when") or "")),
        ]
        comments_body = await self._call(
            access_token,
            account,
            "GET",
            f"/rest/api/content/{item_id}/child/comment",
            params={"expand": "body.view,history", "limit": 50, "depth": "all"},
        )
        comments = [
            Comment(
                id=str(c.get("id")),
                author=str(
                    ((c.get("history") or {}).get("createdBy") or {}).get("displayName") or ""
                ),
                at=(c.get("history") or {}).get("createdDate"),
                body=html_to_markdown(((c.get("body") or {}).get("view") or {}).get("value")),
            )
            for c in comments_body.get("results") or []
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
            body = await self._call(
                access_token,
                account,
                "POST",
                "/rest/api/content",
                json={
                    "type": "page",
                    "title": title,
                    "space": {"key": space},
                    "body": {
                        "storage": {
                            "value": text_to_html_paragraphs(text),
                            "representation": "storage",
                        }
                    },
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
                f"/rest/api/content/{target}",
                params={"expand": "body.storage,version"},
            )
            storage = ((current.get("body") or {}).get("storage") or {}).get("value", "")
            await self._call(
                access_token,
                account,
                "PUT",
                f"/rest/api/content/{target}",
                json={
                    "id": target,
                    "type": current.get("type") or "page",
                    "title": current.get("title"),
                    "version": {"number": int((current.get("version") or {}).get("number", 0)) + 1},
                    "body": {
                        "storage": {
                            "value": storage + text_to_html_paragraphs(text),
                            "representation": "storage",
                        }
                    },
                },
            )
            return ActionResult(
                ("הטקסט נוסף בסוף הדף.", "The text was added to the end of the page."),
                item_id=target,
                item_kind="page",
            )
        if action == "comment":
            current = await self._call(access_token, account, "GET", f"/rest/api/content/{target}")
            await self._call(
                access_token,
                account,
                "POST",
                "/rest/api/content",
                json={
                    "type": "comment",
                    "container": {"id": target, "type": current.get("type") or "page"},
                    "body": {
                        "storage": {
                            "value": text_to_html_paragraphs(text),
                            "representation": "storage",
                        }
                    },
                },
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
                space = await self._call(
                    access_token, account, "GET", f"/rest/api/space/~{account.account_id}"
                )
            except WorkspaceError:
                space = None
            webui = ((space or {}).get("_links") or {}).get("webui")
            if webui:
                return f"{self._web_base(account, space)}{webui}"
        return f"{site}/wiki/home" if site else None
