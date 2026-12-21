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

import base64
import html
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlencode, urlsplit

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


# One cheap read per product, to see that it works on a site for this person.
_PROBES = {
    "confluence": "/ex/confluence/{id}/wiki/api/v2/spaces?limit=1",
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


def _wiki_base(account: ConnectedAccount) -> str:
    # A personal API token without scopes works on the site's own address.
    if account.config.get("via") == "site":
        return f"{str(account.config.get('site_url') or '').rstrip('/')}/wiki"
    return f"{ATLASSIAN_API_BASE}/ex/confluence/{account.config['cloud_id']}/wiki"


# An Atlassian Cloud site: one label under atlassian.net, nothing else, so a
# typed address can't send the person's token anywhere else.
_SITE_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.atlassian\.net$")
TOKEN_PAGE = "https://id.atlassian.com/manage-profile/security/api-tokens"


def site_host(value: str) -> str:
    """acme, acme.atlassian.net or https://acme.atlassian.net/wiki/... →
    acme.atlassian.net; ValueError for anything that isn't a Cloud site."""
    text = value.strip().lower()
    if "://" in text:
        parts = urlsplit(text)
        if parts.scheme != "https" or parts.username or parts.password or parts.port:
            raise ValueError("give the site as https://your-site.atlassian.net")
        text = parts.hostname or ""
    text = text.split("/", 1)[0]
    if "." not in text:
        text = f"{text}.atlassian.net"
    if not _SITE_RE.match(text):
        raise ValueError("the site must be an Atlassian Cloud address such as acme.atlassian.net")
    return text


def _lacking_note(lacking: dict[str, list[str]]) -> str:
    scopes = [scope for missing in lacking.values() for scope in missing]
    if not scopes:
        return ""
    return (
        ". The Atlassian app didn't give these permissions: "
        + ", ".join(scopes)
        + ". A system admin adds them in developer.atlassian.com, under the app's "
        "Permissions, then you connect again"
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
            # Atlassian lists a site once per product it was granted for
            # (a Jira container and a Confluence container with the same
            # id, each with its own scopes): join them into one site.
            merged: dict[str, dict] = {}
            for r in resources_resp.json():
                if not r.get("id"):
                    continue
                entry = merged.setdefault(str(r["id"]), {**r, "scopes": []})
                entry["scopes"] = [*entry["scopes"], *(r.get("scopes") or [])]
            for r in merged.values():
                cloud_id = r["id"]
                granted = [p for p in site_products(r["scopes"]) if p in wanted]
                if cloud_id in seen or not granted:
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
        given = set(tokens.scopes)
        lacking = {
            product: [scope for scope in PRODUCT_SCOPES[product] if scope not in given]
            for product in self.settings.atlassian_products
        }
        if not sites:
            names = ", ".join(PRODUCT_NAMES[p] for p in self.settings.atlassian_products)
            if refused:
                raise OAuthExchangeError(
                    "Atlassian refused " + "; ".join(refused[:3]) + _lacking_note(lacking)
                )
            raise OAuthExchangeError(
                f"this Atlassian account has no site with {names}" + _lacking_note(lacking)
            )
        # The site with the most of the chosen products is the one used;
        # all of them are kept, for an org that allows only some sites.
        site = max(sites, key=lambda s: len(s["products"]))
        # What was asked for but can't be used, and why: shown where the
        # tool would be, so nobody wonders why Jira isn't there.
        missing = {
            product: {
                "scopes": lacking.get(product, []),
                "reason": next(
                    (r for r in refused if r.startswith(PRODUCT_NAMES[product] + " on ")), ""
                ),
            }
            for product in self.settings.atlassian_products
            if product not in site["products"]
        }
        me = me_resp.json()
        who = me.get("name") or me.get("email") or "Atlassian"
        account = ConnectedAccount(
            account_id=me.get("account_id", ""),
            account_name=f"{who} @ {site['site_name']}",
            config={**site, "sites": sites, "missing": missing},
        )
        return tokens, account

    supports_token = True

    async def connect_with_token(
        self, site: str, email: str, api_token: str
    ) -> tuple[OAuthTokens, ConnectedAccount]:
        """A person's own Atlassian API token (id.atlassian.com), for when
        no Atlassian app is set up or they'd rather not use it. A token
        with scopes works through api.atlassian.com; one without scopes
        works on the site's own address. Each chosen product is asked once,
        and only the ones that answer are kept."""
        host = site_host(site)
        email = email.strip()
        if "@" not in email or len(email) > 320:
            raise ValueError("give the email address of the Atlassian account the token belongs to")
        if not api_token.strip() or len(api_token) > 1000:
            raise ValueError("paste the API token")
        auth = "Basic " + base64.b64encode(f"{email}:{api_token.strip()}".encode()).decode()
        headers = {"Authorization": auth, "Accept": "application/json"}
        wanted = list(self.settings.atlassian_products)
        async with http.async_client() as client:
            try:
                info = await client.get(f"https://{host}/_edge/tenant_info")
            except httpx.HTTPError as exc:
                raise OAuthExchangeError(f"couldn't reach {host}") from exc
            cloud_id = (info.json() or {}).get("cloudId") if info.status_code == 200 else None
            if not cloud_id:
                raise OAuthExchangeError(f"{host} isn't an Atlassian Cloud site")
            refused: list[str] = []
            found: dict[str, list[str]] = {}
            for via, base in (("gateway", ATLASSIAN_API_BASE), ("site", f"https://{host}")):
                works = []
                for product in wanted:
                    path = _PROBES[product].format(id=cloud_id)
                    if via == "site":
                        path = path.split(f"/{cloud_id}", 1)[1]
                    try:
                        response = await client.get(f"{base}{path}", headers=headers)
                    except httpx.HTTPError:
                        continue
                    if response.status_code == 200:
                        works.append(product)
                    elif via == "gateway":
                        said = _said(response)
                        refused.append(
                            f"{PRODUCT_NAMES[product]}: HTTP {response.status_code}"
                            + (f" {said}" if said else "")
                        )
                if works:
                    found[via] = works
                    break
        if not found:
            raise OAuthExchangeError(
                "Atlassian refused the token ("
                + "; ".join(refused[:3])
                + "). Check the email, that the token hasn't expired, and that a token with "
                "scopes has the ones listed on this page"
            )
        via, products = next(iter(found.items()))
        site_url = f"https://{host}"
        site_entry = {
            "cloud_id": cloud_id,
            "site_url": site_url,
            "site_name": host.split(".", 1)[0],
            "products": products,
        }
        missing = {
            product: {"scopes": [], "reason": "the API token doesn't reach it"}
            for product in wanted
            if product not in products
        }
        account = ConnectedAccount(
            account_id=email,
            account_name=f"{email} @ {host.split('.', 1)[0]}",
            config={
                **site_entry,
                "sites": [site_entry],
                "missing": missing,
                "via": via,
                "method": "token",
            },
        )
        return OAuthTokens(access_token=auth, refresh_token=None, expires_at=None), account

    async def refresh(self, refresh_token: str) -> OAuthTokens:
        body = await self._token_request(
            {"grant_type": "refresh_token", "refresh_token": refresh_token}
        )
        return _tokens_from(body, previous_refresh=refresh_token)

    def _base(self, account: ConnectedAccount) -> str:
        return _wiki_base(account)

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

    def unavailable_reason(self, tool_id: str, account: ConnectedAccount) -> str | None:
        """Why a tool the system offers isn't on this connection."""
        if self.tool_available(tool_id, account):
            return None
        missing = account.config.get("missing")
        names = ("jira", "jsm") if tool_id == "jira" else (tool_id,)
        if isinstance(missing, dict):
            for product in names:
                info = missing.get(product)
                if not isinstance(info, dict):
                    continue
                scopes = [str(s) for s in info.get("scopes") or []]
                if scopes:
                    return (
                        f"Atlassian didn't give {PRODUCT_NAMES[product]}'s permissions to this "
                        f"connection ({', '.join(scopes)}). A system admin adds them to the "
                        "Atlassian app, then you connect again."
                    )
                if info.get("reason") and account.config.get("method") == "token":
                    return (
                        f"the API token doesn't reach {PRODUCT_NAMES[product]}; connect with a "
                        "token made for it, or one without scopes"
                    )
                if info.get("reason"):
                    return f"Atlassian refused it: {info['reason']}"
        return (
            "your Atlassian connection was made before this tool was turned on; "
            "connect again to add it"
        )

    def tool_available(self, tool_id: str, account: ConnectedAccount) -> bool:
        products = products_of(account)
        if tool_id == "jira":
            return "jira" in products or "jsm" in products
        return tool_id in products

    def _confluence_tools(self, access_token: str, account: ConnectedAccount) -> list[ToolSpec]:
        base = self._base(account)
        headers = {
            "Authorization": workspace.auth_header(access_token),
            "Accept": "application/json",
        }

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
                headers={
                    "Authorization": workspace.auth_header(access_token),
                    "Accept": "application/json",
                },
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
        if account.account_id and account.config.get("method") != "token":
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
