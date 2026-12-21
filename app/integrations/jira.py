"""Jira (and Jira Service Management) through the person's Atlassian
connection.

Atlassian keeps one grant per OAuth app and person, and a new consent
replaces the old one, so Jira isn't a connection of its own: the
Atlassian connection (app/integrations/confluence.py, provider name
"confluence" for the connections made before Jira) asks for the
permissions of every product a system admin turned on, and this module
is Jira's part of it: its agent tools, its screen in the "Collaboration
tools" area, and its updates.

Every call goes through `https://api.atlassian.com/ex/jira/{cloud_id}`
with the person's own token. Searches use the current JQL endpoint
(`POST /rest/api/3/search/jql`, paged by `nextPageToken`; the old
`/rest/api/3/search` was removed). Text written to Jira is sent as
Atlassian Document Format; text read from it comes back rendered to
HTML and is shown as Markdown (app/integrations/markup.py).

Jira can push changes (dynamic webhooks for OAuth apps), but only to a
public https address with a widely trusted certificate, so an installed
system on an internal network couldn't receive them: updates are pulled
instead, like Confluence's.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from app.integrations import http, workspace
from app.integrations.base import READ_PERMISSIONS, WRITE_PERMISSIONS, truncate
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

if TYPE_CHECKING:
    from app.integrations.base import ConnectedAccount, IncomingUpdate

ATLASSIAN_API_BASE = "https://api.atlassian.com"

# Atlassian's classic scopes (developer.atlassian.com, "Scopes for OAuth
# 2.0 (3LO) and Forge apps"): read and search issues, create and edit
# them and their comments, and read people's names.
JIRA_SCOPES = ("read:jira-work", "write:jira-work", "read:jira-user")
# Jira Service Management's: the person's requests, and commenting on them.
JSM_SCOPES = ("read:servicedesk-request", "write:servicedesk-request")

TOOL_NAMES = (
    "jira_search",
    "jira_get_issue",
    "jira_create_issue",
    "jira_add_comment",
    "jira_transition_issue",
)

_READ = "read:jira-work"
_WRITE = "write:jira-work"
_PAGE = 25
_FIELDS = ["summary", "status", "assignee", "priority", "updated", "issuetype", "project"]
_TONE = {"new": "info", "indeterminate": "warn", "done": "good"}
_TEXT = FieldSpec("text", ("טקסט", "Text"), kind="textarea", required=True)

WORKSPACE = WorkspaceSpec(
    layout="issues",
    collections=(
        CollectionSpec(
            "mine", ("משויכות אליי", "Assigned to me"), icon="user", searchable=True, needs=(_READ,)
        ),
        CollectionSpec(
            "reported", ("פתחתי", "Reported by me"), icon="ticket", searchable=True, needs=(_READ,)
        ),
        CollectionSpec(
            "recent", ("צפיתי לאחרונה", "Recently viewed"), icon="clock", needs=(_READ,)
        ),
        CollectionSpec("projects", ("פרויקטים", "Projects"), icon="folder", needs=(_READ,)),
        CollectionSpec(
            "project_issues",
            ("משימות הפרויקט", "Project issues"),
            icon="list",
            searchable=True,
            needs=(_READ,),
            hidden=True,
        ),
        CollectionSpec(
            "search",
            ("חיפוש (JQL)", "Search (JQL)"),
            icon="search",
            searchable=True,
            needs_query=True,
            needs=(_READ,),
        ),
        CollectionSpec(
            "requests",
            ("הבקשות שלי לשירות", "My service requests"),
            icon="inbox",
            needs=("read:servicedesk-request",),
        ),
        CollectionSpec("transitions", ("מעברים", "Transitions"), needs=(_READ,), hidden=True),
    ),
    actions=(
        ActionSpec(
            "create_issue",
            ("משימה חדשה", "New issue"),
            on="collection",
            applies_to=("mine", "reported", "projects", "project_issues"),
            needs=(_WRITE,),
            fields=(
                FieldSpec(
                    "project",
                    ("פרויקט", "Project"),
                    kind="select",
                    required=True,
                    options_from="projects",
                    from_parent=True,
                ),
                FieldSpec(
                    "type",
                    ("סוג", "Type"),
                    kind="select",
                    required=True,
                    options=(
                        ("Task", ("משימה", "Task")),
                        ("Bug", ("באג", "Bug")),
                        ("Story", ("סיפור", "Story")),
                    ),
                ),
                FieldSpec("summary", ("כותרת", "Summary"), required=True),
                FieldSpec("description", ("תיאור", "Description"), kind="textarea"),
            ),
        ),
        ActionSpec(
            "comment",
            ("תגובה", "Comment"),
            on="item",
            applies_to=("issue",),
            needs=(_WRITE,),
            fields=(_TEXT,),
        ),
        ActionSpec(
            "transition",
            ("שינוי סטטוס", "Change status"),
            on="item",
            applies_to=("issue",),
            needs=(_WRITE,),
            fields=(
                FieldSpec(
                    "transition",
                    ("סטטוס חדש", "New status"),
                    kind="select",
                    required=True,
                    options_from="transitions",
                    options_for_target=True,
                ),
            ),
        ),
        ActionSpec(
            "assign_to_me",
            ("לקחת אליי", "Assign to me"),
            on="item",
            applies_to=("issue",),
            needs=(_WRITE,),
            fields=(),
        ),
        ActionSpec(
            "request_comment",
            ("תגובה לבקשה", "Reply to the request"),
            on="item",
            applies_to=("request",),
            needs=("write:servicedesk-request",),
            fields=(_TEXT,),
        ),
    ),
)


def adf(text: str) -> dict[str, Any]:
    """Plain text as an Atlassian Document Format document: a paragraph
    per block, a hard break per line."""
    paragraphs = []
    for block in [b for b in text.strip().split("\n\n") if b.strip()]:
        content: list[dict[str, Any]] = []
        for i, line in enumerate(block.splitlines()):
            if i:
                content.append({"type": "hardBreak"})
            if line:
                content.append({"type": "text", "text": line})
        paragraphs.append({"type": "paragraph", "content": content})
    return {"type": "doc", "version": 1, "content": paragraphs}


def _jql_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _name(person: Any) -> str:
    return str((person or {}).get("displayName") or "") if isinstance(person, dict) else ""


def jira_base(account: ConnectedAccount) -> str:
    # A personal API token without scopes works on the site's own address.
    if account.config.get("via") == "site":
        return str(account.config.get("site_url") or "").rstrip("/")
    return f"{ATLASSIAN_API_BASE}/ex/jira/{account.config['cloud_id']}"


def _site(account: ConnectedAccount) -> str:
    return str(account.config.get("site_url") or "").rstrip("/")


def _issue_item(issue: dict, site: str) -> Item:
    fields = issue.get("fields") or {}
    status = fields.get("status") or {}
    category = (status.get("statusCategory") or {}).get("key")
    key = str(issue.get("key") or issue.get("id"))
    parts = [key, (fields.get("project") or {}).get("name"), _name(fields.get("assignee"))]
    return Item(
        id=key,
        title=str(fields.get("summary") or key),
        kind="issue",
        subtitle=" · ".join(p for p in parts if p) or None,
        url=f"{site}/browse/{key}" if site else None,
        updated_at=fields.get("updated"),
        status=status.get("name"),
        status_tone=_TONE.get(str(category), "neutral"),
    )


class JiraWorkspace:
    """Jira's screen, with the Atlassian connection's token."""

    async def _call(
        self, token: str, account: ConnectedAccount, method: str, path: str, **kw: Any
    ) -> Any:
        return await workspace.call("Jira", method, f"{jira_base(account)}{path}", token, **kw)

    async def _search(
        self, token: str, account: ConnectedAccount, jql: str, cursor: str | None
    ) -> Listing:
        payload: dict[str, Any] = {"jql": jql, "maxResults": _PAGE, "fields": _FIELDS}
        if cursor:
            payload["nextPageToken"] = cursor
        body = await self._call(token, account, "POST", "/rest/api/3/search/jql", json=payload)
        site = _site(account)
        items = [_issue_item(i, site) for i in body.get("issues") or []]
        return Listing(items, body.get("nextPageToken") or None)

    async def list_items(
        self,
        access_token: str,
        account: ConnectedAccount,
        collection: str,
        parent: str | None,
        query: str | None,
        cursor: str | None,
    ) -> Listing:
        text = f" AND text ~ {_jql_quote(query)}" if query else ""
        if collection == "mine":
            jql = f"assignee = currentUser() AND statusCategory != Done{text} ORDER BY updated DESC"
        elif collection == "reported":
            jql = f"reporter = currentUser(){text} ORDER BY updated DESC"
        elif collection == "recent":
            jql = "issuekey in issueHistory() ORDER BY lastViewed DESC"
        elif collection == "project_issues":
            if not parent:
                raise WorkspaceError(400, "pick a project first")
            jql = f"project = {_jql_quote(parent)}{text} ORDER BY updated DESC"
        elif collection == "search":
            if not query:
                return Listing([])
            # A query that reads as JQL is used as it is; anything else is
            # a text search.
            looks_jql = any(op in query for op in ("=", "~", " ORDER BY ", " in ("))
            jql = query if looks_jql else f"text ~ {_jql_quote(query)} ORDER BY updated DESC"
        elif collection == "projects":
            start = int(cursor) if cursor and cursor.isdigit() else 0
            body = await self._call(
                access_token,
                account,
                "GET",
                "/rest/api/3/project/search",
                params={"startAt": start, "maxResults": 50, "orderBy": "name"},
            )
            values = body.get("values") or []
            site = _site(account)
            items = [
                Item(
                    id=str(p.get("key")),
                    title=str(p.get("name") or p.get("key")),
                    kind="project",
                    subtitle=str(p.get("key")),
                    url=f"{site}/browse/{p.get('key')}" if site else None,
                    opens="project_issues",
                )
                for p in values
                if p.get("key")
            ]
            more = not body.get("isLast", True)
            return Listing(items, str(start + len(values)) if more and values else None)
        elif collection == "transitions":
            if not parent:
                return Listing([])
            body = await self._call(
                access_token, account, "GET", f"/rest/api/3/issue/{parent}/transitions"
            )
            return Listing(
                [
                    Item(
                        id=str(t.get("id")),
                        title=str(t.get("name") or (t.get("to") or {}).get("name") or ""),
                        kind="transition",
                    )
                    for t in body.get("transitions") or []
                ]
            )
        elif collection == "requests":
            start = int(cursor) if cursor and cursor.isdigit() else 0
            body = await self._call(
                access_token,
                account,
                "GET",
                "/rest/servicedeskapi/request",
                params={"requestOwnership": "OWNED_REQUESTS", "start": start, "limit": _PAGE},
            )
            values = body.get("values") or []
            items = []
            for r in values:
                status = (r.get("currentStatus") or {}).get("status")
                category = (r.get("currentStatus") or {}).get("statusCategory")
                summary = next(
                    (
                        f.get("value")
                        for f in r.get("requestFieldValues") or []
                        if f.get("fieldId") == "summary"
                    ),
                    None,
                )
                key = str(r.get("issueKey") or r.get("issueId"))
                items.append(
                    Item(
                        id=key,
                        title=str(summary or key),
                        kind="request",
                        subtitle=key,
                        url=((r.get("_links") or {}).get("web")),
                        updated_at=((r.get("createdDate") or {}).get("iso8601")),
                        status=status,
                        status_tone={"NEW": "info", "INDETERMINATE": "warn", "DONE": "good"}.get(
                            str(category), "neutral"
                        ),
                    )
                )
            more = not body.get("isLastPage", True)
            return Listing(items, str(start + len(values)) if more and values else None)
        else:
            raise WorkspaceError(404, f"no collection {collection!r}")
        return await self._search(access_token, account, jql, cursor)

    async def get_item(
        self, access_token: str, account: ConnectedAccount, kind: str, item_id: str
    ) -> ItemDetail:
        site = _site(account)
        if kind == "issue":
            body = await self._call(
                access_token,
                account,
                "GET",
                f"/rest/api/3/issue/{item_id}",
                params={
                    "fields": "summary,status,assignee,reporter,priority,issuetype,project,"
                    "created,updated,duedate,description,comment",
                    "expand": "renderedFields",
                },
            )
            fields = body.get("fields") or {}
            rendered = body.get("renderedFields") or {}
            status = fields.get("status") or {}
            category = (status.get("statusCategory") or {}).get("key")
            facts = [
                ("type", (fields.get("issuetype") or {}).get("name")),
                ("priority", (fields.get("priority") or {}).get("name")),
                ("assignee", _name(fields.get("assignee"))),
                ("reporter", _name(fields.get("reporter"))),
                ("project", (fields.get("project") or {}).get("name")),
                ("due", fields.get("duedate")),
                ("created_at", fields.get("created")),
                ("updated_at", fields.get("updated")),
            ]
            raw_comments = ((fields.get("comment") or {}).get("comments")) or []
            rendered_comments = ((rendered.get("comment") or {}).get("comments")) or []
            comments = []
            for i, c in enumerate(raw_comments):
                html_body = rendered_comments[i].get("body") if i < len(rendered_comments) else None
                comments.append(
                    Comment(
                        id=str(c.get("id")),
                        author=_name(c.get("author")),
                        at=c.get("created"),
                        body=html_to_markdown(html_body) if html_body else "",
                    )
                )
            key = str(body.get("key") or item_id)
            return ItemDetail(
                id=key,
                kind="issue",
                title=f"{key} · {fields.get('summary') or ''}".strip(" ·"),
                body=html_to_markdown(rendered.get("description")),
                url=f"{site}/browse/{key}" if site else None,
                facts=[(k, str(v)) for k, v in facts if v],
                comments=comments,
                status=status.get("name"),
                status_tone=_TONE.get(str(category), "neutral"),
            )
        if kind == "request":
            body = await self._call(
                access_token,
                account,
                "GET",
                f"/rest/servicedeskapi/request/{item_id}",
                params={"expand": "requestType,status"},
            )
            values = {
                f.get("fieldId"): f
                for f in body.get("requestFieldValues") or []
                if f.get("fieldId")
            }
            description = values.get("description") or {}
            rendered = (description.get("renderedValue") or {}).get("html")
            comments_body = await self._call(
                access_token,
                account,
                "GET",
                f"/rest/servicedeskapi/request/{item_id}/comment",
                params={"public": "true", "limit": 50, "expand": "renderedBody"},
            )
            comments = [
                Comment(
                    id=str(c.get("id")),
                    author=_name(c.get("author")),
                    at=(c.get("created") or {}).get("iso8601"),
                    body=html_to_markdown((c.get("renderedBody") or {}).get("html"))
                    or str(c.get("body") or ""),
                )
                for c in comments_body.get("values") or []
            ]
            status = (body.get("currentStatus") or {}).get("status")
            key = str(body.get("issueKey") or item_id)
            return ItemDetail(
                id=key,
                kind="request",
                title=f"{key} · {(values.get('summary') or {}).get('value') or ''}".strip(" ·"),
                body=html_to_markdown(rendered)
                if rendered
                else str(description.get("value") or ""),
                url=(body.get("_links") or {}).get("web"),
                facts=[
                    (k, str(v))
                    for k, v in (
                        ("type", (body.get("requestType") or {}).get("name")),
                        ("reporter", _name(body.get("reporter"))),
                        ("created_at", (body.get("createdDate") or {}).get("iso8601")),
                    )
                    if v
                ],
                comments=comments,
                status=status,
            )
        raise WorkspaceError(404, "no such issue")

    async def run_action(
        self,
        access_token: str,
        account: ConnectedAccount,
        action: str,
        target: str | None,
        values: dict,
    ) -> ActionResult:
        if action == "create_issue":
            project = str(values.get("project") or target or "").strip()
            if not project:
                raise WorkspaceError(400, "'project' is required")
            issue_type, summary = require(values, "type", "summary")
            fields: dict[str, Any] = {
                "project": {"key": project},
                "issuetype": {"name": issue_type},
                "summary": summary,
            }
            if str(values.get("description") or "").strip():
                fields["description"] = adf(str(values["description"]))
            body = await self._call(
                access_token, account, "POST", "/rest/api/3/issue", json={"fields": fields}
            )
            key = str(body.get("key") or "")
            site = _site(account)
            return ActionResult(
                ("המשימה נוצרה.", "The issue was created."),
                item_id=key or None,
                item_kind="issue" if key else None,
                url=f"{site}/browse/{key}" if key and site else None,
            )
        if not target:
            raise WorkspaceError(400, "pick an issue first")
        if action == "comment":
            (text,) = require(values, "text")
            await self._call(
                access_token,
                account,
                "POST",
                f"/rest/api/3/issue/{target}/comment",
                json={"body": adf(text)},
            )
            return ActionResult(("התגובה נוספה.", "The comment was added."), target, "issue")
        if action == "transition":
            (transition,) = require(values, "transition")
            await self._call(
                access_token,
                account,
                "POST",
                f"/rest/api/3/issue/{target}/transitions",
                json={"transition": {"id": transition}},
            )
            return ActionResult(("הסטטוס שונה.", "The status was changed."), target, "issue")
        if action == "assign_to_me":
            await self._call(
                access_token,
                account,
                "PUT",
                f"/rest/api/3/issue/{target}/assignee",
                json={"accountId": account.account_id},
            )
            return ActionResult(
                ("המשימה משויכת אליך.", "The issue is assigned to you."), target, "issue"
            )
        if action == "request_comment":
            (text,) = require(values, "text")
            await self._call(
                access_token,
                account,
                "POST",
                f"/rest/servicedeskapi/request/{target}/comment",
                json={"body": text, "public": True},
            )
            return ActionResult(("התגובה נשלחה.", "Your reply was sent."), target, "request")
        raise WorkspaceError(404, f"no action {action!r}")

    async def home_url(self, access_token: str, account: ConnectedAccount) -> str | None:
        site = _site(account)
        return f"{site}/jira/your-work" if site else None


# --- agent tools ------------------------------------------------------------------


def build_tools(access_token: str, account: ConnectedAccount) -> list[ToolSpec]:
    base = jira_base(account)
    site = _site(account)
    headers = {"Authorization": workspace.auth_header(access_token), "Accept": "application/json"}

    def call(method: str, path: str, **kwargs: Any) -> Any:
        with http.sync_client() as client:
            response = client.request(method, f"{base}{path}", headers=headers, **kwargs)
        response.raise_for_status()
        return response.json() if response.content else {}

    def search(args: dict) -> str:
        jql = args.get("jql") or f"text ~ {_jql_quote(args['query'])} ORDER BY updated DESC"
        body = call(
            "POST",
            "/rest/api/3/search/jql",
            json={"jql": jql, "maxResults": min(int(args.get("limit", 10)), 50), "fields": _FIELDS},
        )
        return truncate(
            json.dumps(
                [
                    {
                        "key": i.id,
                        "summary": i.title,
                        "status": i.status,
                        "where": i.subtitle,
                        "url": i.url,
                    }
                    for i in (_issue_item(x, site) for x in body.get("issues") or [])
                ]
            )
        )

    def get_issue(args: dict) -> str:
        body = call(
            "GET",
            f"/rest/api/3/issue/{args['key']}",
            params={
                "expand": "renderedFields",
                "fields": "summary,status,assignee,description,comment",
            },
        )
        fields = body.get("fields") or {}
        rendered = body.get("renderedFields") or {}
        return truncate(
            json.dumps(
                {
                    "key": body.get("key"),
                    "summary": fields.get("summary"),
                    "status": (fields.get("status") or {}).get("name"),
                    "assignee": _name(fields.get("assignee")),
                    "description": html_to_markdown(rendered.get("description")),
                    "comments": [
                        {"author": _name(c.get("author")), "body": html_to_markdown(c.get("body"))}
                        for c in ((rendered.get("comment") or {}).get("comments") or [])
                    ],
                }
            )
        )

    def create_issue(args: dict) -> str:
        fields: dict[str, Any] = {
            "project": {"key": args["project"]},
            "issuetype": {"name": args.get("type") or "Task"},
            "summary": args["summary"],
        }
        if args.get("description"):
            fields["description"] = adf(args["description"])
        body = call("POST", "/rest/api/3/issue", json={"fields": fields})
        return json.dumps({"key": body.get("key")})

    def add_comment(args: dict) -> str:
        call("POST", f"/rest/api/3/issue/{args['key']}/comment", json={"body": adf(args["body"])})
        return json.dumps({"key": args["key"], "commented": True})

    def transition(args: dict) -> str:
        available = call("GET", f"/rest/api/3/issue/{args['key']}/transitions")
        wanted = str(args["to"]).strip().lower()
        match = next(
            (
                t
                for t in available.get("transitions") or []
                if wanted
                in (
                    str(t.get("name", "")).lower(),
                    str((t.get("to") or {}).get("name", "")).lower(),
                )
            ),
            None,
        )
        if match is None:
            names = [t.get("name") for t in available.get("transitions") or []]
            return json.dumps({"error": f"no transition to {args['to']!r}", "available": names})
        call(
            "POST",
            f"/rest/api/3/issue/{args['key']}/transitions",
            json={"transition": {"id": match["id"]}},
        )
        return json.dumps({"key": args["key"], "status": match.get("name")})

    where = account.config.get("site_name") or "Jira"
    return [
        ToolSpec(
            name="jira_search",
            description=f"Search {where}'s Jira as the user. Pass `query` for text, or `jql`.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "jql": {"type": "string"},
                    "limit": {"type": "integer", "maximum": 50},
                },
            },
            handler=search,
            permissions=READ_PERMISSIONS,
        ),
        ToolSpec(
            name="jira_get_issue",
            description="Read one Jira issue (summary, status, description, comments) by key.",
            parameters={
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
            },
            handler=get_issue,
            permissions=READ_PERMISSIONS,
        ),
        ToolSpec(
            name="jira_create_issue",
            description="Create a Jira issue as the user in a project.",
            parameters={
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "Project key"},
                    "summary": {"type": "string"},
                    "description": {"type": "string"},
                    "type": {"type": "string", "description": "Issue type name, e.g. Task"},
                },
                "required": ["project", "summary"],
            },
            handler=create_issue,
            permissions=WRITE_PERMISSIONS,
        ),
        ToolSpec(
            name="jira_add_comment",
            description="Add a comment to a Jira issue as the user.",
            parameters={
                "type": "object",
                "properties": {"key": {"type": "string"}, "body": {"type": "string"}},
                "required": ["key", "body"],
            },
            handler=add_comment,
            permissions=WRITE_PERMISSIONS,
        ),
        ToolSpec(
            name="jira_transition_issue",
            description="Move a Jira issue to another status by the status's name.",
            parameters={
                "type": "object",
                "properties": {"key": {"type": "string"}, "to": {"type": "string"}},
                "required": ["key", "to"],
            },
            handler=transition,
            permissions=WRITE_PERMISSIONS,
        ),
    ]


async def fetch_updates(
    access_token: str, account: ConnectedAccount, since: datetime | None
) -> list[IncomingUpdate]:
    """Issues the person is assigned to, reported or watches that changed
    since the last pull. JQL compares dates in the person's own Jira time
    zone, so the window is relative ("-15m"), not a timestamp."""
    from app.integrations.base import IncomingUpdate

    minutes = 24 * 60
    if since is not None:
        delta = datetime.now(timezone.utc) - since.astimezone(timezone.utc)
        minutes = max(1, min(int(delta.total_seconds() // 60) + 2, 7 * 24 * 60))
    jql = (
        "(assignee = currentUser() OR reporter = currentUser() OR watcher = currentUser()) "
        f'AND updated >= "-{minutes}m" ORDER BY updated DESC'
    )
    async with http.async_client() as client:
        response = await client.post(
            f"{jira_base(account)}/rest/api/3/search/jql",
            headers={
                "Authorization": workspace.auth_header(access_token),
                "Accept": "application/json",
            },
            json={"jql": jql, "maxResults": 50, "fields": _FIELDS},
        )
    response.raise_for_status()
    updates = []
    for issue in response.json().get("issues") or []:
        fields = issue.get("fields") or {}
        key = issue.get("key")
        if not key:
            continue
        status = (fields.get("status") or {}).get("name")
        updates.append(
            IncomingUpdate(
                external_id=f"jira:{key}:{fields.get('updated')}",
                event_type="issue.updated",
                summary=f"{key} {fields.get('summary') or ''} ({status})".strip(),
                payload={"product": "jira", "key": key, "status": status},
            )
        )
    return updates
