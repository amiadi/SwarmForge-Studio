"""The "Collaboration tools" area (web interface /app/collab): what a
connected service offers its user directly, beyond the agent tools.

Every provider that implements a workspace describes it in the same plain
terms, so one API serves every service and each one still gets a screen
that suits it (`layout`: a document reader for Confluence, a chat for
Slack, an issue list for Jira, ...):

- collections: the lists the user browses (Confluence: recently updated
  pages, spaces; Slack: channels, direct messages, search). A collection
  can be searchable, and an item in it can open another collection (a
  space opens its pages).
- items: one thing to read (a page, a channel's messages), with its text
  as Markdown (app/integrations/markup.py), facts and comments/replies.
- actions: what the user may do (create a page, comment, post). Each one
  says which of the service's permissions (OAuth scopes) it needs; an
  action the connection wasn't granted isn't offered, and neither is a
  collection the user can't read. That is "as far as the connection's
  permissions allow": the service's own consent screen decides, not us.
- the user's own place in the service (`home_url`), for the button
  "Open my personal area".

Everything runs as the user, with their own token, only when they click:
nothing here acts unattended, and each write is recorded in the audit log
(app/api/routers/collab.py).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx

from app.integrations import http

# A label in both of the interface's languages: (Hebrew, English).
Label = tuple[str, str]


class WorkspaceError(Exception):
    """The service refused or failed a request. `status` is what the API
    answers with: 409 when the connection must be renewed, 403 when the
    service says the user may not, 404, 400 for a bad request, else 502."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message

    @classmethod
    def from_response(cls, response: httpx.Response, service: str) -> WorkspaceError:
        detail = _service_message(response)
        code = response.status_code
        if code == 401:
            # The service's own words say why: an expired or revoked token
            # ("Unauthorized"), or a permission the connection lacks ("scope
            # does not match"), which needs the app's permissions first.
            if "scope" in detail.lower():
                return cls(
                    403,
                    f"{service} says this connection lacks a permission this needs "
                    f"({detail}); the system admin adds it to the app, then you reconnect",
                )
            said = f" ({detail})" if detail else ""
            return cls(409, f"{service} no longer accepts this connection{said}; reconnect it")
        if code == 403:
            return cls(403, f"{service} refused: {detail or 'not allowed for this account'}")
        if code == 404:
            return cls(404, f"{service} has no such item, or it isn't visible to you")
        if code in (400, 409, 422):
            return cls(400, f"{service} refused the request: {detail or code}")
        if code == 429:
            return cls(429, f"{service} asks to slow down; try again in a minute")
        return cls(502, f"{service} answered HTTP {code}")


def _service_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return ""
    if isinstance(body, dict):
        for key in ("message", "errorMessage", "error_description", "error"):
            value = body.get(key)
            if isinstance(value, str) and value:
                return value[:300]
            if isinstance(value, dict) and isinstance(value.get("message"), str):
                return str(value["message"])[:300]
        messages = body.get("errorMessages")
        if isinstance(messages, list) and messages:
            return "; ".join(str(m) for m in messages)[:300]
    return ""


@dataclass(frozen=True)
class FieldSpec:
    """One field of an action's form. `kind`: text, textarea or select.
    A select takes its choices from `options`, or from the items of the
    collection `options_from`."""

    name: str
    label: Label
    kind: str = "text"
    required: bool = False
    options: tuple[tuple[str, Label], ...] = ()
    options_from: str | None = None
    # Filled from the action's target when it has one (a page's space).
    from_parent: bool = False
    # The choices depend on the item the action is on (an issue's
    # transitions): `options_from` is listed with the item as its parent.
    options_for_target: bool = False


@dataclass(frozen=True)
class ActionSpec:
    """Something the user can do. `on`: "collection" (make a new item in
    it) or "item" (comment, reply, append to the item shown)."""

    id: str
    label: Label
    on: str
    fields: tuple[FieldSpec, ...]
    needs: tuple[str, ...] = ()
    # The collections (for on="collection") or item kinds (on="item") it applies to.
    applies_to: tuple[str, ...] = ()
    # Sent with the user's click as-is: say plainly what it does there.
    confirm: Label | None = None


@dataclass(frozen=True)
class CollectionSpec:
    id: str
    label: Label
    icon: str = "list"
    searchable: bool = False
    needs: tuple[str, ...] = ()
    # Only reached by opening an item of another collection (a space's pages).
    hidden: bool = False
    # A search collection shows nothing until the user types.
    needs_query: bool = False


@dataclass
class Item:
    id: str
    title: str
    kind: str
    subtitle: str | None = None
    url: str | None = None
    updated_at: str | None = None
    # Opening it browses this collection with the item as its parent,
    # instead of showing the item itself (a space opens its pages).
    opens: str | None = None
    # A short status to show as a badge (a Jira issue's status).
    status: str | None = None
    status_tone: str | None = None  # neutral, info, good, warn
    # Who it's from / who wrote it, for chat and mail.
    author: str | None = None
    unread: bool = False


@dataclass
class Comment:
    author: str
    body: str
    at: str | None = None
    id: str | None = None


@dataclass
class ItemDetail:
    id: str
    kind: str
    title: str
    body: str = ""
    url: str | None = None
    facts: list[tuple[str, str]] = field(default_factory=list)
    comments: list[Comment] = field(default_factory=list)
    # For a chat channel: the messages, oldest first, in `comments`.
    status: str | None = None
    status_tone: str | None = None


@dataclass
class Listing:
    items: list[Item]
    next_cursor: str | None = None


@dataclass
class ActionResult:
    message: Label
    item_id: str | None = None
    item_kind: str | None = None
    url: str | None = None


@dataclass(frozen=True)
class WorkspaceSpec:
    """What a provider's area looks like. `layout` picks the screen the
    web interface draws: docs, chat, issues, mail, code."""

    layout: str
    collections: tuple[CollectionSpec, ...]
    actions: tuple[ActionSpec, ...] = ()
    home_label: Label = ("פתח את האזור האישי שלי", "Open my personal area")


def granted(needs: Sequence[str], scopes: Iterable[str]) -> bool:
    """Whether the connection was granted every scope in `needs`. A
    connection whose service didn't report its scopes is taken as having
    what it asked for: the service still refuses what it wasn't given."""
    have = set(scopes)
    if not have:
        return True
    return all(need in have for need in needs)


def describe(spec: WorkspaceSpec, scopes: Iterable[str]) -> dict[str, Any]:
    """The spec as the API sends it, without what the scopes don't allow."""
    scopes = list(scopes)
    collections = [c for c in spec.collections if granted(c.needs, scopes)]
    actions = [a for a in spec.actions if granted(a.needs, scopes)]
    missing = [a.id for a in spec.actions if not granted(a.needs, scopes)] + [
        c.id for c in spec.collections if not granted(c.needs, scopes)
    ]
    return {
        "layout": spec.layout,
        "home_label": list(spec.home_label),
        "collections": [asdict(c) for c in collections],
        "actions": [asdict(a) for a in actions],
        "not_granted": missing,
    }


def find_action(spec: WorkspaceSpec, action_id: str) -> ActionSpec | None:
    return next((a for a in spec.actions if a.id == action_id), None)


def find_collection(spec: WorkspaceSpec, collection_id: str) -> CollectionSpec | None:
    return next((c for c in spec.collections if c.id == collection_id), None)


def auth_header(token: str) -> str:
    """The Authorization value for a stored token: an OAuth access token
    is sent as Bearer; a personal API token is stored ready as Basic."""
    return token if token.startswith("Basic ") else f"Bearer {token}"


async def call(
    service: str,
    method: str,
    url: str,
    token: str,
    *,
    headers: dict[str, str] | None = None,
    **kwargs: Any,
) -> Any:
    """One request to a service as the user; JSON back, or WorkspaceError."""
    sent = {"Authorization": auth_header(token), "Accept": "application/json", **(headers or {})}
    try:
        async with http.async_client() as client:
            response = await client.request(method, url, headers=sent, **kwargs)
    except httpx.HTTPError as exc:
        raise WorkspaceError(502, f"couldn't reach {service}: {type(exc).__name__}") from exc
    if response.status_code >= 400:
        raise WorkspaceError.from_response(response, service)
    if response.status_code == 204 or not response.content:
        return {}
    try:
        return response.json()
    except ValueError as exc:
        raise WorkspaceError(502, f"{service} answered with something that isn't JSON") from exc


def require(values: dict[str, Any], *names: str) -> list[str]:
    """The named form values, trimmed; WorkspaceError 400 if one is empty."""
    out = []
    for name in names:
        value = str(values.get(name) or "").strip()
        if not value:
            raise WorkspaceError(400, f"'{name}' is required")
        out.append(value)
    return out
