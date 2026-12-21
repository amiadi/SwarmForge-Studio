"""Bitbucket Cloud as a personal connection.

Bitbucket doesn't use Atlassian's developer console: a system admin adds
an OAuth consumer in a Bitbucket workspace's settings (Workspace settings
> OAuth consumers), with this system's callback address and its
permissions, and copies its key and secret to the Integrations page. Any
Bitbucket user can then connect their own account through it; Bitbucket
matches the redirect address against the consumer's callback as a prefix.

Access tokens last two hours and come with a refresh token, which
Bitbucket rotates (from May 2026): each refresh stores the new one. Every
call goes to api.bitbucket.org with the bearer header, as the person.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from app.integrations import http, workspace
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
from app.integrations.markup import html_to_markdown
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

AUTHORIZE_URL = "https://bitbucket.org/site/oauth2/authorize"
TOKEN_URL = "https://bitbucket.org/site/oauth2/access_token"
API = "https://api.bitbucket.org/2.0"
# Set on the OAuth consumer itself, not asked for in the sign-in.
APP_SCOPES = ("account", "repository", "pullrequest")
_TONE = {"OPEN": "info", "MERGED": "good", "DECLINED": "neutral", "SUPERSEDED": "neutral"}

WORKSPACE = WorkspaceSpec(
    layout="code",
    collections=(
        CollectionSpec(
            "my_prs", ("ה-PR שלי", "My pull requests"), icon="code", needs=("pullrequest",)
        ),
        CollectionSpec("repos", ("מאגרים", "Repositories"), icon="folder", needs=("repository",)),
        CollectionSpec(
            "repo_prs", ("PR פתוחים", "Open pull requests"), needs=("pullrequest",), hidden=True
        ),
    ),
    actions=(
        ActionSpec(
            "comment",
            ("תגובה", "Comment"),
            on="item",
            applies_to=("pr",),
            needs=("pullrequest",),
            fields=(FieldSpec("text", ("טקסט", "Text"), kind="textarea", required=True),),
        ),
        ActionSpec(
            "approve",
            ("אישור", "Approve"),
            on="item",
            applies_to=("pr",),
            needs=("pullrequest",),
            fields=(),
            confirm=("לאשר את ה-PR הזה בשמך?", "Approve this pull request as you?"),
        ),
    ),
)


def _scopes(body: dict) -> tuple[str, ...]:
    """Bitbucket's granted scopes (`scope`, or `scopes` before May 2026),
    with the ones each implies: `pullrequest:write` also reads."""
    raw = body.get("scope") or body.get("scopes") or ""
    found: set[str] = set()
    for scope in str(raw).replace(",", " ").split():
        found.add(scope)
        base, _, level = scope.partition(":")
        if level in ("write", "admin"):
            found.add(base)
        if level == "admin":
            found.add(f"{base}:write")
    return tuple(sorted(found))


def _tokens(body: dict, previous_refresh: str | None = None) -> OAuthTokens:
    if not body.get("access_token"):
        raise OAuthExchangeError("Bitbucket didn't return an access token")
    expires_in = body.get("expires_in")
    return OAuthTokens(
        access_token=body["access_token"],
        refresh_token=body.get("refresh_token") or previous_refresh,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in)
        if isinstance(expires_in, int)
        else None,
        scopes=_scopes(body),
    )


def _pr_id(full_name: str, number: object) -> str:
    return f"{full_name}#{number}"


def _split(item_id: str) -> tuple[str, str]:
    full_name, _, number = item_id.rpartition("#")
    if not full_name or "/" not in full_name or not number.isdigit():
        raise WorkspaceError(404, "no such pull request")
    return full_name, number


def _who(account: ConnectedAccount) -> str:
    return quote(str(account.config.get("uuid") or account.account_id), safe="")


def _pr_api(full_name: str, number: object) -> str:
    return f"{API}/repositories/{_repo_path(full_name)}/pullrequests/{int(str(number))}"


def _repo_path(full_name: str) -> str:
    owner, _, slug = full_name.partition("/")
    return f"{quote(owner, safe='')}/{quote(slug, safe='')}"


def _pr_item(pr: dict) -> Item:
    full_name = ((pr.get("destination") or {}).get("repository") or {}).get("full_name") or ""
    return Item(
        id=_pr_id(full_name, pr.get("id")),
        title=str(pr.get("title") or ""),
        kind="pr",
        subtitle=" · ".join(
            p for p in (full_name, ((pr.get("author") or {}).get("display_name"))) if p
        )
        or None,
        url=((pr.get("links") or {}).get("html") or {}).get("href"),
        updated_at=pr.get("updated_on"),
        status=pr.get("state"),
        status_tone=_TONE.get(str(pr.get("state")), "neutral"),
    )


def _next(body: dict) -> str | None:
    """Bitbucket's next page is a full address; only one on its own API
    is followed."""
    nxt = body.get("next")
    if isinstance(nxt, str) and urlsplit(nxt).netloc == "api.bitbucket.org":
        return nxt
    return None


class BitbucketProvider(IntegrationProvider):
    name = "bitbucket"
    display_name = "Bitbucket"
    vendor = "Atlassian"
    tool_names = (
        "bitbucket_list_pull_requests",
        "bitbucket_get_pull_request",
        "bitbucket_comment_pull_request",
    )
    supports_sync = True
    workspace = WORKSPACE
    app_scopes = APP_SCOPES

    def is_configured(self) -> bool:
        return bool(self.settings.bitbucket_client_id and self.settings.bitbucket_client_secret)

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        self._require_configured()
        query = urlencode(
            {
                "client_id": self.settings.bitbucket_client_id,
                "response_type": "code",
                "state": state,
                "redirect_uri": redirect_uri,
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    async def _token(self, data: dict[str, str]) -> dict:
        self._require_configured()
        assert self.settings.bitbucket_client_id and self.settings.bitbucket_client_secret
        async with http.async_client() as client:
            response = await client.post(
                TOKEN_URL,
                data=data,
                auth=(self.settings.bitbucket_client_id, self.settings.bitbucket_client_secret),
            )
        if response.status_code != 200:
            raise OAuthExchangeError(f"Bitbucket answered HTTP {response.status_code}")
        return response.json()

    async def exchange_code(
        self, code: str, redirect_uri: str
    ) -> tuple[OAuthTokens, ConnectedAccount]:
        tokens = _tokens(
            await self._token(
                {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri}
            )
        )
        async with http.async_client() as client:
            me = await client.get(
                f"{API}/user", headers={"Authorization": f"Bearer {tokens.access_token}"}
            )
        if me.status_code != 200:
            raise OAuthExchangeError("couldn't read the Bitbucket account after sign-in")
        user = me.json()
        return tokens, ConnectedAccount(
            account_id=str(user.get("account_id") or user.get("uuid") or ""),
            account_name=str(user.get("display_name") or user.get("nickname") or "Bitbucket"),
            config={"uuid": user.get("uuid"), "nickname": user.get("nickname")},
        )

    async def refresh(self, refresh_token: str) -> OAuthTokens:
        body = await self._token({"grant_type": "refresh_token", "refresh_token": refresh_token})
        return _tokens(body, previous_refresh=refresh_token)

    # --- the "Collaboration tools" area ------------------------------------

    async def _get(self, token: str, url: str, **kw: Any) -> Any:
        return await workspace.call("Bitbucket", "GET", url, token, **kw)

    async def list_items(
        self,
        access_token: str,
        account: ConnectedAccount,
        collection: str,
        parent: str | None,
        query: str | None,
        cursor: str | None,
    ) -> Listing:
        page = cursor if cursor and cursor.startswith(f"{API}/") else None
        if collection == "my_prs":
            who = _who(account)
            body = await self._get(
                access_token,
                page or f"{API}/pullrequests/{who}",
                params=None if page else {"state": "OPEN", "pagelen": 25},
            )
            return Listing([_pr_item(p) for p in body.get("values") or []], _next(body))
        if collection == "repos":
            body = await self._get(
                access_token,
                page or f"{API}/repositories",
                params=None if page else {"role": "member", "sort": "-updated_on", "pagelen": 25},
            )
            items = [
                Item(
                    id=str(r.get("full_name")),
                    title=str(r.get("name") or r.get("full_name")),
                    kind="repo",
                    subtitle=str(r.get("full_name")),
                    url=((r.get("links") or {}).get("html") or {}).get("href"),
                    updated_at=r.get("updated_on"),
                    opens="repo_prs",
                    status="private" if r.get("is_private") else None,
                )
                for r in body.get("values") or []
                if r.get("full_name")
            ]
            return Listing(items, _next(body))
        if collection == "repo_prs":
            if not parent or "/" not in parent:
                raise WorkspaceError(400, "pick a repository first")
            body = await self._get(
                access_token,
                page or f"{API}/repositories/{_repo_path(parent)}/pullrequests",
                params=None if page else {"state": "OPEN", "pagelen": 25},
            )
            return Listing([_pr_item(p) for p in body.get("values") or []], _next(body))
        raise WorkspaceError(404, f"no collection {collection!r}")

    async def get_item(
        self, access_token: str, account: ConnectedAccount, kind: str, item_id: str
    ) -> ItemDetail:
        if kind != "pr":
            raise WorkspaceError(404, "no such pull request")
        full_name, number = _split(item_id)
        base = f"{API}/repositories/{_repo_path(full_name)}/pullrequests/{number}"
        pr = await self._get(access_token, base)
        comments = await self._get(access_token, f"{base}/comments", params={"pagelen": 50})
        source = ((pr.get("source") or {}).get("branch") or {}).get("name")
        dest = ((pr.get("destination") or {}).get("branch") or {}).get("name")
        return ItemDetail(
            id=item_id,
            kind="pr",
            title=f"#{number} · {pr.get('title') or ''}",
            body=html_to_markdown((pr.get("summary") or {}).get("html"))
            or str((pr.get("summary") or {}).get("raw") or ""),
            url=((pr.get("links") or {}).get("html") or {}).get("href"),
            facts=[
                (k, str(v))
                for k, v in (
                    ("repository", full_name),
                    ("branch", f"{source} → {dest}" if source and dest else None),
                    ("from", (pr.get("author") or {}).get("display_name")),
                    ("updated_at", pr.get("updated_on")),
                )
                if v
            ],
            comments=[
                Comment(
                    id=str(c.get("id")),
                    author=str((c.get("user") or {}).get("display_name") or ""),
                    at=c.get("created_on"),
                    body=html_to_markdown((c.get("content") or {}).get("html"))
                    or str((c.get("content") or {}).get("raw") or ""),
                )
                for c in comments.get("values") or []
                if not c.get("deleted")
            ],
            status=pr.get("state"),
            status_tone=_TONE.get(str(pr.get("state")), "neutral"),
        )

    async def run_action(
        self,
        access_token: str,
        account: ConnectedAccount,
        action: str,
        target: str | None,
        values: dict,
    ) -> ActionResult:
        full_name, number = _split(target or "")
        base = f"{API}/repositories/{_repo_path(full_name)}/pullrequests/{number}"
        if action == "comment":
            (text,) = require(values, "text")
            await workspace.call(
                "Bitbucket",
                "POST",
                f"{base}/comments",
                access_token,
                json={"content": {"raw": text}},
            )
            return ActionResult(("התגובה נוספה.", "The comment was added."), target, "pr")
        if action == "approve":
            await workspace.call("Bitbucket", "POST", f"{base}/approve", access_token)
            return ActionResult(("אישרת את ה-PR.", "You approved the pull request."), target, "pr")
        raise WorkspaceError(404, f"no action {action!r}")

    async def home_url(self, access_token: str, account: ConnectedAccount) -> str | None:
        return "https://bitbucket.org/dashboard/overview"

    def update_target(self, event_type: str, payload: dict) -> tuple[str, str, str] | None:
        pr = payload.get("pr")
        return ("bitbucket", "pr", str(pr)) if pr else None

    # --- agent tools and updates -------------------------------------------

    def build_tools(self, access_token: str, account: ConnectedAccount) -> list[ToolSpec]:
        headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}

        def get(url: str, params: dict | None = None) -> dict:
            with http.sync_client() as client:
                response = client.get(url, headers=headers, params=params)
            response.raise_for_status()
            return response.json()

        def list_prs(args: dict) -> str:
            repo = args.get("repository")
            if repo:
                url = f"{API}/repositories/{_repo_path(repo)}/pullrequests"
            else:
                url = f"{API}/pullrequests/{_who(account)}"
            body = get(url, {"state": args.get("state", "OPEN"), "pagelen": 25})
            return truncate(json.dumps([vars(_pr_item(p)) for p in body.get("values") or []]))

        def get_pr(args: dict) -> str:
            base = _pr_api(args["repository"], args["id"])
            pr = get(base)
            return truncate(
                json.dumps(
                    {
                        "title": pr.get("title"),
                        "state": pr.get("state"),
                        "description": (pr.get("summary") or {}).get("raw"),
                        "author": (pr.get("author") or {}).get("display_name"),
                    }
                )
            )

        def comment(args: dict) -> str:
            base = _pr_api(args["repository"], args["id"])
            with http.sync_client() as client:
                response = client.post(
                    f"{base}/comments", headers=headers, json={"content": {"raw": args["body"]}}
                )
            response.raise_for_status()
            return json.dumps({"commented": True})

        repo_id = {
            "repository": {"type": "string", "description": "workspace/repository"},
            "id": {"type": "integer"},
        }
        return [
            ToolSpec(
                name="bitbucket_list_pull_requests",
                description="List the user's open Bitbucket pull requests, or a repository's.",
                parameters={
                    "type": "object",
                    "properties": {"repository": {"type": "string"}, "state": {"type": "string"}},
                },
                handler=list_prs,
                permissions=READ_PERMISSIONS,
            ),
            ToolSpec(
                name="bitbucket_get_pull_request",
                description="Read one Bitbucket pull request.",
                parameters={
                    "type": "object",
                    "properties": repo_id,
                    "required": ["repository", "id"],
                },
                handler=get_pr,
                permissions=READ_PERMISSIONS,
            ),
            ToolSpec(
                name="bitbucket_comment_pull_request",
                description="Comment on a Bitbucket pull request as the user.",
                parameters={
                    "type": "object",
                    "properties": {**repo_id, "body": {"type": "string"}},
                    "required": ["repository", "id", "body"],
                },
                handler=comment,
                permissions=WRITE_PERMISSIONS,
            ),
        ]

    async def fetch_updates(
        self, access_token: str, account: ConnectedAccount, since: datetime | None
    ) -> list[IncomingUpdate]:
        since = since or datetime.now(timezone.utc) - timedelta(days=1)
        who = quote(str(account.config.get("uuid") or account.account_id), safe="")
        async with http.async_client() as client:
            response = await client.get(
                f"{API}/pullrequests/{who}",
                headers={"Authorization": f"Bearer {access_token}"},
                params={"state": "OPEN", "pagelen": 50, "sort": "-updated_on"},
            )
        response.raise_for_status()
        updates = []
        for pr in response.json().get("values") or []:
            updated = pr.get("updated_on")
            try:
                when = datetime.fromisoformat(str(updated).replace("Z", "+00:00"))
            except ValueError:
                continue
            if when < since:
                continue
            item = _pr_item(pr)
            updates.append(
                IncomingUpdate(
                    external_id=f"bitbucket:{item.id}:{updated}",
                    event_type="pullrequest.updated",
                    summary=f"{item.title} ({item.subtitle})",
                    payload={"pr": item.id, "state": pr.get("state")},
                    occurred_at=when,
                )
            )
        return updates
