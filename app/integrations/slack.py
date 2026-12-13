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


def _expires_at(expires_in: object) -> datetime | None:
    if isinstance(expires_in, int) and expires_in > 0:
        return datetime.now(timezone.utc) + timedelta(seconds=expires_in)
    return None


def _check(body: dict) -> dict:
    if not body.get("ok"):
        raise RuntimeError(f"Slack API error: {body.get('error', 'unknown')}")
    return body


class SlackProvider(IntegrationProvider):
    name = "slack"
    display_name = "Slack"
    tool_names = (
        "slack_post_message",
        "slack_list_channels",
        "slack_read_channel",
        "slack_read_thread",
        "slack_search_messages",
    )
    supports_events = True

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
