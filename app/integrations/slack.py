"""Slack as a personal connection: the user's own *user token*.

Uses Slack's OAuth v2 flow with `user_scope` only (no bot scopes), so
every tool call acts as the person who connected — posting as them,
reading the channels and DMs they can read, searching what they can
search. That's what "as close as possible to how the user already works"
means for Slack; an org's shared bot stays Phase 4's job
(app/connectors/slack.py).

Updates arrive pushed, through the Slack app's Events API subscription
(`POST /v1/integrations/slack/events`, see app/api/routers/integrations.py):
Slack sends each event with the `authorizations` it applies to, and the
event lands in the inbox of whichever connected user it's for.
"""

import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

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

SLACK_AUTHORIZE_URL = "https://slack.com/oauth/v2/authorize"
SLACK_API_BASE = "https://slack.com/api"

USER_SCOPES = (
    "channels:read",
    "channels:history",
    "groups:read",
    "groups:history",
    "im:read",
    "im:history",
    "mpim:read",
    "mpim:history",
    "chat:write",
    "search:read",
    "users:read",
)


# What a connected user's inbox hears about, through the Events API
# (each needs the matching *:history user scope above).
USER_EVENTS = ("message.channels", "message.groups", "message.im", "message.mpim")
SLACK_NEW_APP_URL = "https://api.slack.com/apps"


def app_manifest(redirect_uri: str, events_url: str | None, name: str = "SwarmForge") -> dict:
    """The Slack app this server needs, as a Slack app manifest
    (https://docs.slack.dev/reference/app-manifest): user scopes only, the
    redirect address, token rotation, and the user events when Slack can
    reach this server (`events_url`). Slack asks the admin to verify the
    events address once after creating the app."""
    settings: dict = {
        "org_deploy_enabled": False,
        "socket_mode_enabled": False,
        "token_rotation_enabled": True,
    }
    if events_url:
        settings["event_subscriptions"] = {
            "request_url": events_url,
            "user_events": list(USER_EVENTS),
        }
    return {
        "display_information": {
            "name": name[:35],
            "description": "Lets you work with Slack from SwarmForge Studio, as yourself.",
        },
        "oauth_config": {"redirect_urls": [redirect_uri], "scopes": {"user": list(USER_SCOPES)}},
        "settings": settings,
    }


def new_app_link(manifest: dict) -> str:
    """Opens Slack's "Create an app" with the manifest filled in."""
    return f"{SLACK_NEW_APP_URL}?" + urlencode(
        {"new_app": "1", "manifest_json": json.dumps(manifest, separators=(",", ":"))}
    )


def _expires_at(expires_in: object) -> datetime | None:
    if isinstance(expires_in, int) and expires_in > 0:
        return datetime.now(timezone.utc) + timedelta(seconds=expires_in)
    return None


_MESSAGE = FieldSpec("text", ("הודעה", "Message"), kind="textarea", required=True)

WORKSPACE = WorkspaceSpec(
    layout="chat",
    home_label=("פתח את Slack שלי", "Open my Slack"),
    collections=(
        CollectionSpec("channels", ("ערוצים", "Channels"), icon="list", needs=("channels:read",)),
        CollectionSpec(
            "dms",
            ("הודעות ישירות", "Direct messages"),
            icon="user",
            needs=("im:read", "users:read"),
        ),
        CollectionSpec(
            "search",
            ("חיפוש הודעות", "Search messages"),
            icon="search",
            searchable=True,
            needs_query=True,
            needs=("search:read",),
        ),
    ),
    actions=(
        ActionSpec(
            "post",
            ("שליחת הודעה", "Send a message"),
            on="item",
            applies_to=("channel",),
            needs=("chat:write",),
            fields=(_MESSAGE,),
        ),
        ActionSpec(
            "reply",
            ("תשובה בשרשור", "Reply in thread"),
            on="item",
            applies_to=("message",),
            needs=("chat:write",),
            fields=(_MESSAGE,),
        ),
    ),
)

# Slack's errors that mean the stored token no longer works, or lacks a scope.
_EXPIRED = {"invalid_auth", "token_revoked", "token_expired", "account_inactive", "not_authed"}
_FORBIDDEN = {"missing_scope", "not_in_channel", "restricted_action", "is_archived"}
_NOT_FOUND = {"channel_not_found", "thread_not_found", "message_not_found", "user_not_found"}
_LINK = re.compile(r"<(https?://[^|>]+)(?:\|([^>]+))?>")
_MENTION = re.compile(r"<@([A-Z0-9]+)(?:\|[^>]+)?>")
_CHANNEL_REF = re.compile(r"<#[A-Z0-9]+\|([^>]+)>")


def _slack_error(body: dict) -> WorkspaceError:
    error = str(body.get("error") or "unknown")
    if error in _EXPIRED:
        return WorkspaceError(409, "Slack no longer accepts this connection; reconnect it")
    if error in _FORBIDDEN:
        return WorkspaceError(403, f"Slack refused: {error}")
    if error in _NOT_FOUND:
        return WorkspaceError(404, "Slack has no such conversation, or it isn't visible to you")
    if error == "ratelimited":
        return WorkspaceError(429, "Slack asks to slow down; try again in a minute")
    return WorkspaceError(400, f"Slack refused the request: {error}")


def _ts_iso(ts: object) -> str | None:
    try:
        return datetime.fromtimestamp(float(str(ts)), tz=timezone.utc).isoformat()
    except (TypeError, ValueError):
        return None


def _check(body: dict) -> dict:
    if not body.get("ok"):
        raise RuntimeError(f"Slack API error: {body.get('error', 'unknown')}")
    return body


class SlackProvider(IntegrationProvider):
    name = "slack"
    display_name = "Slack"
    vendor = "Slack"
    tool_names = (
        "slack_post_message",
        "slack_list_channels",
        "slack_read_channel",
        "slack_read_thread",
        "slack_search_messages",
    )
    supports_events = True
    workspace = WORKSPACE

    def is_configured(self) -> bool:
        return bool(self.settings.slack_client_id and self.settings.slack_client_secret)

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        self._require_configured()
        query = urlencode(
            {
                "client_id": self.settings.slack_client_id,
                "user_scope": ",".join(USER_SCOPES),
                "redirect_uri": redirect_uri,
                "state": state,
            }
        )
        return f"{SLACK_AUTHORIZE_URL}?{query}"

    async def _oauth_access(self, data: dict[str, str]) -> dict:
        self._require_configured()
        assert self.settings.slack_client_id and self.settings.slack_client_secret
        async with http.async_client() as client:
            response = await client.post(
                f"{SLACK_API_BASE}/oauth.v2.access",
                data={
                    **data,
                    "client_id": self.settings.slack_client_id,
                    "client_secret": self.settings.slack_client_secret,
                },
            )
        if response.status_code != 200:
            raise OAuthExchangeError(f"Slack answered HTTP {response.status_code}")
        body = response.json()
        if not body.get("ok"):
            raise OAuthExchangeError(f"Slack refused the request: {body.get('error', 'unknown')}")
        return body

    async def exchange_code(
        self, code: str, redirect_uri: str
    ) -> tuple[OAuthTokens, ConnectedAccount]:
        body = await self._oauth_access({"code": code, "redirect_uri": redirect_uri})
        authed_user = body.get("authed_user") or {}
        access_token = authed_user.get("access_token")
        if not access_token or not authed_user.get("id"):
            raise OAuthExchangeError("Slack didn't return a user token")
        team = body.get("team") or {}
        tokens = OAuthTokens(
            access_token=access_token,
            refresh_token=authed_user.get("refresh_token"),
            expires_at=_expires_at(authed_user.get("expires_in")),
            scopes=tuple(s for s in (authed_user.get("scope") or "").split(",") if s),
        )
        account = ConnectedAccount(
            account_id=authed_user["id"],
            account_name=team.get("name") or team.get("id") or "Slack",
            config={"team_id": team.get("id"), "team_name": team.get("name")},
        )
        return tokens, account

    async def refresh(self, refresh_token: str) -> OAuthTokens:
        # Only reachable for Slack apps with token rotation turned on;
        # without it, user tokens don't expire and carry no refresh token.
        body = await self._oauth_access(
            {"grant_type": "refresh_token", "refresh_token": refresh_token}
        )
        source = body.get("authed_user") or body
        if not source.get("access_token"):
            raise OAuthExchangeError("Slack didn't return a refreshed token")
        return OAuthTokens(
            access_token=source["access_token"],
            refresh_token=source.get("refresh_token") or refresh_token,
            expires_at=_expires_at(source.get("expires_in")),
            scopes=tuple(s for s in (source.get("scope") or "").split(",") if s),
        )

    async def revoke(self, access_token: str) -> None:
        async with http.async_client() as client:
            await client.post(
                f"{SLACK_API_BASE}/auth.revoke",
                headers={"Authorization": f"Bearer {access_token}"},
            )

    def build_tools(self, access_token: str, account: ConnectedAccount) -> list[ToolSpec]:
        headers = {"Authorization": f"Bearer {access_token}"}

        def get(method: str, params: dict) -> dict:
            with http.sync_client() as client:
                response = client.get(f"{SLACK_API_BASE}/{method}", headers=headers, params=params)
            response.raise_for_status()
            return _check(response.json())

        def post(method: str, payload: dict) -> dict:
            with http.sync_client() as client:
                response = client.post(f"{SLACK_API_BASE}/{method}", headers=headers, json=payload)
            response.raise_for_status()
            return _check(response.json())

        def post_message(args: dict) -> str:
            payload = {"channel": args["channel"], "text": args["text"]}
            if args.get("thread_ts"):
                payload["thread_ts"] = args["thread_ts"]
            body = post("chat.postMessage", payload)
            return json.dumps({"channel": body.get("channel"), "ts": body.get("ts")})

        def list_channels(args: dict) -> str:
            body = get(
                "conversations.list",
                {
                    "types": "public_channel,private_channel,mpim,im",
                    "exclude_archived": "true",
                    "limit": min(int(args.get("limit", 100)), 200),
                },
            )
            channels = [
                {"id": c.get("id"), "name": c.get("name") or c.get("user"), "is_im": c.get("is_im")}
                for c in body.get("channels", [])
            ]
            return truncate(json.dumps(channels))

        def _messages(body: dict) -> str:
            messages = [
                {"user": m.get("user"), "ts": m.get("ts"), "text": m.get("text")}
                for m in body.get("messages", [])
            ]
            return truncate(json.dumps(messages))

        def read_channel(args: dict) -> str:
            limit = min(int(args.get("limit", 20)), 100)
            return _messages(
                get("conversations.history", {"channel": args["channel"], "limit": limit})
            )

        def read_thread(args: dict) -> str:
            return _messages(
                get("conversations.replies", {"channel": args["channel"], "ts": args["ts"]})
            )

        def search_messages(args: dict) -> str:
            count = min(int(args.get("count", 20)), 100)
            body = get("search.messages", {"query": args["query"], "count": count})
            matches = [
                {
                    "channel": (m.get("channel") or {}).get("name"),
                    "user": m.get("username") or m.get("user"),
                    "ts": m.get("ts"),
                    "text": m.get("text"),
                    "permalink": m.get("permalink"),
                }
                for m in (body.get("messages") or {}).get("matches", [])
            ]
            return truncate(json.dumps(matches))

        workspace = account.account_name
        return [
            ToolSpec(
                name="slack_post_message",
                description=(
                    f"Post a Slack message as the user in the {workspace} workspace. "
                    "Pass thread_ts to reply in a thread."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "channel": {"type": "string", "description": "Channel or DM id"},
                        "text": {"type": "string"},
                        "thread_ts": {"type": "string"},
                    },
                    "required": ["channel", "text"],
                },
                handler=post_message,
                permissions=WRITE_PERMISSIONS,
            ),
            ToolSpec(
                name="slack_list_channels",
                description=f"List the channels and DMs the user can see in {workspace}.",
                parameters={
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "maximum": 200}},
                },
                handler=list_channels,
                permissions=READ_PERMISSIONS,
            ),
            ToolSpec(
                name="slack_read_channel",
                description="Read the most recent messages in a Slack channel or DM.",
                parameters={
                    "type": "object",
                    "properties": {
                        "channel": {"type": "string"},
                        "limit": {"type": "integer", "maximum": 100},
                    },
                    "required": ["channel"],
                },
                handler=read_channel,
                permissions=READ_PERMISSIONS,
            ),
            ToolSpec(
                name="slack_read_thread",
                description="Read every reply in a Slack thread.",
                parameters={
                    "type": "object",
                    "properties": {
                        "channel": {"type": "string"},
                        "ts": {"type": "string", "description": "The thread's parent ts"},
                    },
                    "required": ["channel", "ts"],
                },
                handler=read_thread,
                permissions=READ_PERMISSIONS,
            ),
            ToolSpec(
                name="slack_search_messages",
                description="Search Slack messages the user can see (Slack search syntax).",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "count": {"type": "integer", "maximum": 100},
                    },
                    "required": ["query"],
                },
                handler=search_messages,
                permissions=READ_PERMISSIONS,
            ),
        ]

    # --- the "Collaboration tools" area ------------------------------------

    async def _api(
        self, token: str, method: str, params: dict | None = None, payload: dict | None = None
    ) -> dict:
        if payload is not None:
            body = await workspace.call(
                "Slack",
                "POST",
                f"{SLACK_API_BASE}/{method}",
                token,
                headers={"Content-Type": "application/json; charset=utf-8"},
                json=payload,
            )
        else:
            body = await workspace.call(
                "Slack", "GET", f"{SLACK_API_BASE}/{method}", token, params=params or {}
            )
        if not body.get("ok"):
            raise _slack_error(body)
        return body

    async def _names(self, token: str, user_ids: set[str]) -> dict[str, str]:
        names: dict[str, str] = {}
        for user_id in sorted(user_ids)[:40]:
            try:
                user = (await self._api(token, "users.info", {"user": user_id})).get("user") or {}
            except WorkspaceError:
                continue
            profile = user.get("profile") or {}
            names[user_id] = str(
                profile.get("display_name") or user.get("real_name") or user.get("name") or user_id
            )
        return names

    @staticmethod
    def _text(text: str, names: dict[str, str]) -> str:
        text = _MENTION.sub(lambda m: "@" + names.get(m.group(1), m.group(1)), text or "")
        text = _CHANNEL_REF.sub(lambda m: "#" + m.group(1), text)
        text = _LINK.sub(lambda m: f"[{m.group(2) or m.group(1)}]({m.group(1)})", text)
        return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")

    def _channel_url(self, account: ConnectedAccount, channel: str) -> str:
        return f"https://app.slack.com/client/{account.config.get('team_id') or ''}/{channel}"

    async def list_items(
        self,
        access_token: str,
        account: ConnectedAccount,
        collection: str,
        parent: str | None,
        query: str | None,
        cursor: str | None,
    ) -> Listing:
        if collection == "search":
            if not query:
                return Listing([])
            page = int(cursor) if cursor and cursor.isdigit() else 1
            body = await self._api(
                access_token,
                "search.messages",
                {"query": query, "count": 25, "page": page, "sort": "timestamp"},
            )
            messages = body.get("messages") or {}
            items = []
            for m in messages.get("matches") or []:
                channel = m.get("channel") or {}
                if not channel.get("id") or not m.get("ts"):
                    continue
                items.append(
                    Item(
                        id=f"{channel['id']}:{m['ts']}",
                        title=self._text(str(m.get("text") or ""), {})[:200],
                        kind="message",
                        subtitle=f"#{channel.get('name')}" if channel.get("name") else None,
                        url=m.get("permalink"),
                        updated_at=_ts_iso(m.get("ts")),
                        author=m.get("username"),
                    )
                )
            paging = messages.get("paging") or {}
            more = int(paging.get("page") or page) < int(paging.get("pages") or 0)
            return Listing(items, str(page + 1) if more else None)
        if collection not in ("channels", "dms"):
            raise WorkspaceError(404, f"no collection {collection!r}")
        types = "public_channel,private_channel" if collection == "channels" else "im,mpim"
        params = {"types": types, "exclude_archived": "true", "limit": 100}
        if cursor:
            params["cursor"] = cursor
        body = await self._api(access_token, "conversations.list", params)
        channels = body.get("channels") or []
        names = (
            await self._names(access_token, {c["user"] for c in channels if c.get("user")})
            if collection == "dms"
            else {}
        )
        items = []
        for c in channels:
            if not c.get("id"):
                continue
            if c.get("is_im"):
                title = names.get(c.get("user") or "", c.get("user") or "")
            elif c.get("is_mpim"):
                title = (
                    str(c.get("name") or "")
                    .removeprefix("mpdm-")
                    .removesuffix("-1")
                    .replace("--", ", ")
                )
            else:
                title = f"#{c.get('name')}"
            if query and query.lower() not in title.lower():
                continue
            items.append(
                Item(
                    id=str(c["id"]),
                    title=title,
                    kind="channel",
                    subtitle=(
                        (c.get("topic") or {}).get("value")
                        or (c.get("purpose") or {}).get("value")
                        or None
                    ),
                    url=self._channel_url(account, str(c["id"])),
                    status="private" if c.get("is_private") and not c.get("is_im") else None,
                )
            )
        items.sort(key=lambda i: i.title.lower())
        next_cursor = (body.get("response_metadata") or {}).get("next_cursor") or None
        return Listing(items, next_cursor)

    async def _messages(self, token: str, body: dict, oldest_first: bool) -> list[Comment]:
        messages = [m for m in body.get("messages") or [] if m.get("ts")]
        if not oldest_first:
            messages.reverse()
        ids = {str(m["user"]) for m in messages if m.get("user")}
        for m in messages:
            ids.update(_MENTION.findall(m.get("text") or ""))
        names = await self._names(token, ids)
        return [
            Comment(
                id=str(m["ts"]),
                author=names.get(str(m.get("user")), str(m.get("username") or m.get("user") or "")),
                at=_ts_iso(m["ts"]),
                body=self._text(str(m.get("text") or ""), names),
            )
            for m in messages
        ]

    async def get_item(
        self, access_token: str, account: ConnectedAccount, kind: str, item_id: str
    ) -> ItemDetail:
        if kind == "channel":
            info = (await self._api(access_token, "conversations.info", {"channel": item_id})).get(
                "channel"
            ) or {}
            history = await self._api(
                access_token, "conversations.history", {"channel": item_id, "limit": 50}
            )
            if info.get("is_im"):
                title = (await self._names(access_token, {str(info.get("user"))})).get(
                    str(info.get("user")), "Direct message"
                )
            else:
                title = f"#{info.get('name') or item_id}"
            topic = (
                (info.get("topic") or {}).get("value")
                or (info.get("purpose") or {}).get("value")
                or ""
            )
            return ItemDetail(
                id=item_id,
                kind="channel",
                title=title,
                body=self._text(topic, {}),
                url=self._channel_url(account, item_id),
                comments=await self._messages(access_token, history, oldest_first=False),
            )
        if kind == "message" and ":" in item_id:
            channel, ts = item_id.split(":", 1)
            replies = await self._api(
                access_token, "conversations.replies", {"channel": channel, "ts": ts, "limit": 100}
            )
            comments = await self._messages(access_token, replies, oldest_first=True)
            first = comments[0] if comments else None
            return ItemDetail(
                id=item_id,
                kind="message",
                title=(first.body[:120] if first else "Thread"),
                url=self._channel_url(account, channel),
                facts=[("from", first.author)] if first else [],
                comments=comments,
            )
        raise WorkspaceError(404, "no such conversation")

    async def run_action(
        self,
        access_token: str,
        account: ConnectedAccount,
        action: str,
        target: str | None,
        values: dict,
    ) -> ActionResult:
        (text,) = require(values, "text")
        if action == "post" and target:
            await self._api(
                access_token, "chat.postMessage", payload={"channel": target, "text": text}
            )
            return ActionResult(("ההודעה נשלחה.", "The message was sent."), target, "channel")
        if action == "reply" and target and ":" in target:
            channel, ts = target.split(":", 1)
            await self._api(
                access_token,
                "chat.postMessage",
                payload={"channel": channel, "text": text, "thread_ts": ts},
            )
            return ActionResult(("התשובה נשלחה.", "The reply was sent."), target, "message")
        raise WorkspaceError(
            400 if action in ("post", "reply") else 404, f"can't run {action!r} here"
        )

    def update_target(self, event_type: str, payload: dict) -> tuple[str, str, str] | None:
        channel = payload.get("channel")
        if not isinstance(channel, str) or not channel:
            return None
        thread = payload.get("thread_ts")
        if isinstance(thread, str) and thread:
            return ("slack", "message", f"{channel}:{thread}")
        return ("slack", "channel", channel)

    async def home_url(self, access_token: str, account: ConnectedAccount) -> str | None:
        team = account.config.get("team_id")
        return f"https://app.slack.com/client/{team}" if team else "https://app.slack.com/client"


def updates_from_event(body: dict) -> tuple[list[tuple[str, str]], IncomingUpdate | None]:
    """Turns one Events API `event_callback` payload into the
    `(team_id, slack_user_id)` pairs it's addressed to and the update to
    record for each. Returns `([], None)` for anything else."""
    if body.get("type") != "event_callback":
        return [], None
    event = body.get("event") or {}
    team_id = body.get("team_id") or ""
    targets = [
        (a.get("team_id") or team_id, a["user_id"])
        for a in body.get("authorizations") or []
        if a.get("user_id")
    ]
    if not targets:  # older payloads
        targets = [(team_id, user) for user in body.get("authed_users") or []]

    event_type = event.get("type", "unknown")
    if event.get("subtype"):
        event_type = f"{event_type}.{event['subtype']}"
    where = event.get("channel") or ""
    text = (event.get("text") or "").strip()
    summary = f"{event_type} in {where}: {text[:300]}" if where else f"{event_type}: {text[:300]}"
    occurred_at = None
    if isinstance(body.get("event_time"), int):
        occurred_at = datetime.fromtimestamp(body["event_time"], tz=timezone.utc)
    update = IncomingUpdate(
        external_id=body.get("event_id") or f"{where}:{event.get('ts', '')}",
        event_type=event_type,
        summary=summary,
        payload=event,
        occurred_at=occurred_at,
    )
    return targets, update
