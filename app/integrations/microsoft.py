"""Microsoft 365 as a personal connection, through Microsoft Graph with
the person's own (delegated) permissions: Outlook mail and calendar,
OneDrive files, and Teams chats for work accounts.

Who signs in where:
- someone without an org (a personal space) signs in at `common`: a
  personal Microsoft account (outlook.com) or a work one;
- someone in an org signs in through the org's own Microsoft tenant when
  its admin set one (org collaboration settings), else at `organizations`
  (work accounts only), and with the org's own Entra app when its admin
  saved one, else with the system's.

The system's app must accept both kinds of account
(`AzureADandPersonalMicrosoftAccount`). Since late 2025 a new tenant's
default ("Microsoft-managed") consent policy doesn't let people approve
mail, calendar or chat permissions themselves, so an org's Microsoft
admin approves them once for everyone (`admin_consent_url`).

Graph can push changes only to a public https address, so updates are
pulled while the person has the area open, like Confluence's.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from app.api.secrets import decrypt_secret
from app.integrations import http, workspace
from app.integrations.base import (
    READ_PERMISSIONS,
    CollabTool,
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

LOGIN = "https://login.microsoftonline.com"
GRAPH = "https://graph.microsoft.com/v1.0"
GRAPH_RESOURCE = "https://graph.microsoft.com"
# The tenant id Microsoft gives every personal account.
PERSONAL_TENANT = "9188040d-6c67-4c5b-b112-36a304b66dad"

BASE_SCOPES = ("openid", "profile", "offline_access", "User.Read")
GRAPH_SCOPES = ("Mail.ReadWrite", "Mail.Send", "Calendars.ReadWrite", "Files.ReadWrite")
# Teams chats exist only for work accounts.
WORK_SCOPES = ("Chat.Read", "ChatMessage.Send")


def scopes_for(work_only: bool) -> tuple[str, ...]:
    return (*BASE_SCOPES, *GRAPH_SCOPES, *(WORK_SCOPES if work_only else ()))


def _full(scope: str) -> str:
    return scope if scope in BASE_SCOPES else f"{GRAPH_RESOURCE}/{scope}"


def _tenant_of(id_token: str | None) -> str | None:
    """The `tid` claim of Microsoft's id token. Only read, not verified:
    it says which kind of account this is, and the token came straight
    from Microsoft's token endpoint over https."""
    if not id_token or id_token.count(".") < 2:
        return None
    payload = id_token.split(".")[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except ValueError:
        return None
    tid = claims.get("tid")
    return str(tid) if tid else None


def _tokens(body: dict, previous_refresh: str | None = None) -> OAuthTokens:
    if not body.get("access_token"):
        raise OAuthExchangeError("Microsoft didn't return an access token")
    expires_in = body.get("expires_in")
    return OAuthTokens(
        access_token=body["access_token"],
        refresh_token=body.get("refresh_token") or previous_refresh,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=int(str(expires_in)))
        if str(expires_in or "").isdigit()
        else None,
        # Graph names its scopes in full or short; keep the short names.
        scopes=tuple(
            s.removeprefix(f"{GRAPH_RESOURCE}/") for s in str(body.get("scope") or "").split()
        ),
    )


def _who(person: Any) -> str:
    address = (person or {}).get("emailAddress") or {}
    return str(address.get("name") or address.get("address") or "")


def _addresses(people: Any) -> str:
    return ", ".join(str((p.get("emailAddress") or {}).get("address") or "") for p in people or [])


def _when(value: Any) -> str | None:
    """Graph's {dateTime, timeZone} (UTC unless asked otherwise) as ISO."""
    if isinstance(value, dict) and value.get("dateTime"):
        text = str(value["dateTime"])
        return text if text.endswith("Z") or "+" in text[10:] else f"{text[:19]}Z"
    return None


def _size(value: Any) -> str | None:
    if not isinstance(value, int):
        return None
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024  # type: ignore[assignment]
    return None


def _next(body: dict) -> str | None:
    """Graph's next page is a full address; only one on Graph is followed."""
    nxt = body.get("@odata.nextLink")
    if isinstance(nxt, str) and urlsplit(nxt).netloc == "graph.microsoft.com":
        return nxt
    return None


_TEXT = FieldSpec("text", ("טקסט", "Text"), kind="textarea", required=True)

OUTLOOK = WorkspaceSpec(
    layout="mail",
    home_label=("פתח את Outlook שלי", "Open my Outlook"),
    collections=(
        CollectionSpec(
            "inbox",
            ("דואר נכנס", "Inbox"),
            icon="inbox",
            searchable=True,
            needs=("Mail.ReadWrite",),
        ),
        CollectionSpec("sent", ("נשלחו", "Sent"), icon="send", needs=("Mail.ReadWrite",)),
        CollectionSpec(
            "calendar",
            ("יומן: שבועיים קדימה", "Calendar: next two weeks"),
            icon="calendar",
            needs=("Calendars.ReadWrite",),
        ),
    ),
    actions=(
        ActionSpec(
            "send_mail",
            ("הודעה חדשה", "New message"),
            on="collection",
            applies_to=("inbox", "sent"),
            needs=("Mail.Send",),
            fields=(
                FieldSpec(
                    "to", ("אל (כתובות מופרדות בפסיק)", "To (comma-separated)"), required=True
                ),
                FieldSpec("subject", ("נושא", "Subject"), required=True),
                FieldSpec("body", ("תוכן", "Message"), kind="textarea", required=True),
            ),
            confirm=("לשלוח את ההודעה עכשיו בשמך?", "Send this message now, as you?"),
        ),
        ActionSpec(
            "reply",
            ("תשובה", "Reply"),
            on="item",
            applies_to=("message",),
            needs=("Mail.Send",),
            fields=(_TEXT,),
            confirm=("לשלוח את התשובה עכשיו בשמך?", "Send this reply now, as you?"),
        ),
        ActionSpec(
            "new_event",
            ("אירוע חדש", "New event"),
            on="collection",
            applies_to=("calendar",),
            needs=("Calendars.ReadWrite",),
            fields=(
                FieldSpec("subject", ("נושא", "Subject"), required=True),
                FieldSpec("start", ("התחלה", "Starts"), kind="datetime", required=True),
                FieldSpec("end", ("סיום", "Ends"), kind="datetime", required=True),
                FieldSpec("location", ("מיקום", "Location")),
            ),
        ),
    ),
)

ONEDRIVE = WorkspaceSpec(
    layout="docs",
    home_label=("פתח את OneDrive שלי", "Open my OneDrive"),
    collections=(
        CollectionSpec(
            "files",
            ("הקבצים שלי", "My files"),
            icon="folder",
            searchable=True,
            needs=("Files.ReadWrite",),
        ),
        CollectionSpec("recent", ("אחרונים", "Recent"), icon="clock", needs=("Files.ReadWrite",)),
        CollectionSpec(
            "folder", ("תיקייה", "Folder"), icon="folder", needs=("Files.ReadWrite",), hidden=True
        ),
    ),
    actions=(
        ActionSpec(
            "new_text_file",
            ("קובץ טקסט חדש", "New text file"),
            on="collection",
            applies_to=("files", "folder"),
            needs=("Files.ReadWrite",),
            fields=(
                FieldSpec("name", ("שם הקובץ", "File name"), required=True),
                FieldSpec("text", ("תוכן", "Content"), kind="textarea", required=True),
            ),
        ),
    ),
)

TEAMS = WorkspaceSpec(
    layout="chat",
    home_label=("פתח את Teams שלי", "Open my Teams"),
    collections=(CollectionSpec("chats", ("צ'אטים", "Chats"), icon="chat", needs=("Chat.Read",)),),
    actions=(
        ActionSpec(
            "post",
            ("שליחת הודעה", "Send a message"),
            on="item",
            applies_to=("chat",),
            needs=("ChatMessage.Send",),
            fields=(FieldSpec("text", ("הודעה", "Message"), kind="textarea", required=True),),
        ),
    ),
)


class MicrosoftProvider(IntegrationProvider):
    name = "microsoft365"
    display_name = "Microsoft 365"
    vendor = "Microsoft"
    tool_names = ("outlook_list_messages", "outlook_read_message", "onedrive_search")
    supports_sync = True
    needs_org_settings = True
    app_scopes = scopes_for(True)

    # As the person signs in (`configured_for`): where, and with whose app.
    tenant = "common"
    org_app = False
    _client_id: str | None = None
    _client_secret: str | None = None

    def configured_for(
        self, org_id: str | None, org: dict, account: ConnectedAccount | None = None
    ) -> MicrosoftProvider:
        copy = MicrosoftProvider(self.settings)
        personal = not org_id or org_id.startswith("personal:")
        own_app = not personal and org.get("microsoft_client_id") and org.get("microsoft_secret")
        if account is not None:
            # A saved connection refreshes where it was made.
            copy.tenant = str(account.config.get("tenant") or "common")
            own_app = own_app and account.config.get("org_app")
        else:
            copy.tenant = (
                "common"
                if personal
                else str(org.get("microsoft_tenant") or "").strip() or "organizations"
            )
        if own_app:
            copy.org_app = True
            copy._client_id = str(org["microsoft_client_id"])
            try:
                copy._client_secret = json.loads(decrypt_secret(str(org["microsoft_secret"])))[
                    "secret"
                ]
            except (ValueError, KeyError):
                copy.org_app = False
        return copy

    @property
    def client_id(self) -> str | None:
        return self._client_id if self.org_app else self.settings.microsoft_client_id

    @property
    def client_secret(self) -> str | None:
        return self._client_secret if self.org_app else self.settings.microsoft_client_secret

    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    @property
    def work_only(self) -> bool:
        return self.tenant != "common" and self.tenant != "consumers"

    def authorize_url(self, state: str, redirect_uri: str) -> str:
        self._require_configured()
        query = urlencode(
            {
                "client_id": self.client_id,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "response_mode": "query",
                "scope": " ".join(_full(s) for s in scopes_for(self.work_only)),
                "state": state,
                "prompt": "select_account",
            }
        )
        return f"{LOGIN}/{quote(self.tenant, safe='')}/oauth2/v2.0/authorize?{query}"

    async def _token(self, data: dict[str, str]) -> dict:
        self._require_configured()
        assert self.client_id and self.client_secret
        async with http.async_client() as client:
            response = await client.post(
                f"{LOGIN}/{quote(self.tenant, safe='')}/oauth2/v2.0/token",
                data={**data, "client_id": self.client_id, "client_secret": self.client_secret},
            )
        if response.status_code != 200:
            detail = ""
            try:
                detail = str(response.json().get("error_description") or "").split("\n")[0][:200]
            except ValueError:
                pass
            raise OAuthExchangeError(
                f"Microsoft answered HTTP {response.status_code}"
                + (f": {detail}" if detail else "")
            )
        return response.json()

    async def exchange_code(
        self, code: str, redirect_uri: str
    ) -> tuple[OAuthTokens, ConnectedAccount]:
        body = await self._token(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "scope": " ".join(_full(s) for s in scopes_for(self.work_only)),
            }
        )
        tokens = _tokens(body)
        async with http.async_client() as client:
            me = await client.get(
                f"{GRAPH}/me", headers={"Authorization": f"Bearer {tokens.access_token}"}
            )
        if me.status_code != 200:
            raise OAuthExchangeError("couldn't read the Microsoft account after sign-in")
        user = me.json()
        tid = _tenant_of(body.get("id_token"))
        kind = "personal" if tid == PERSONAL_TENANT else "work"
        return tokens, ConnectedAccount(
            account_id=str(user.get("id") or ""),
            account_name=str(
                user.get("displayName") or user.get("mail") or user.get("userPrincipalName") or ""
            ),
            config={
                "kind": kind,
                "tenant_id": tid,
                "tenant": self.tenant,
                "org_app": self.org_app,
                "email": user.get("mail") or user.get("userPrincipalName"),
            },
        )

    async def refresh(self, refresh_token: str) -> OAuthTokens:
        body = await self._token(
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "scope": " ".join(_full(s) for s in scopes_for(self.work_only)),
            }
        )
        return _tokens(body, previous_refresh=refresh_token)

    def admin_consent_url(self, tenant: str, redirect_uri: str, state: str) -> str:
        """Where an org's Microsoft admin approves the permissions once for
        everyone in the tenant (Microsoft identity platform, v2.0 admin
        consent). Not `common`: a tenant, or `organizations`."""
        query = urlencode(
            {
                "client_id": self.client_id,
                "scope": " ".join(
                    f"{GRAPH_RESOURCE}/{s}" for s in (*GRAPH_SCOPES, *WORK_SCOPES, "User.Read")
                ),
                "redirect_uri": redirect_uri,
                "state": state,
            }
        )
        where = tenant if tenant and tenant not in ("common", "consumers") else "organizations"
        return f"{LOGIN}/{quote(where, safe='')}/v2.0/adminconsent?{query}"

    # --- the "Collaboration tools" area: Outlook, OneDrive, Teams ----------

    def collab_tools(self) -> list[CollabTool]:
        return [
            CollabTool(
                "outlook", "Outlook", self.name, "Microsoft", OUTLOOK, self, OutlookWorkspace()
            ),
            CollabTool(
                "onedrive", "OneDrive", self.name, "Microsoft", ONEDRIVE, self, OneDriveWorkspace()
            ),
            CollabTool("teams", "Teams", self.name, "Microsoft", TEAMS, self, TeamsWorkspace()),
        ]

    def tool_available(self, tool_id: str, account: ConnectedAccount) -> bool:
        if tool_id == "teams":
            return account.config.get("kind") == "work"
        return True

    def update_target(self, event_type: str, payload: dict) -> tuple[str, str, str] | None:
        message = payload.get("message")
        return ("outlook", "message", str(message)) if message else None

    # --- agent tools and updates -------------------------------------------

    def build_tools(self, access_token: str, account: ConnectedAccount) -> list[ToolSpec]:
        headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}

        def get(path: str, params: dict | None = None) -> dict:
            with http.sync_client() as client:
                response = client.get(f"{GRAPH}{path}", headers=headers, params=params)
            response.raise_for_status()
            return response.json()

        def list_messages(args: dict) -> str:
            params: dict[str, Any] = {
                "$top": min(int(args.get("limit", 10)), 50),
                "$select": "id,subject,from,receivedDateTime,bodyPreview,isRead",
            }
            if args.get("query"):
                params["$search"] = f'"{str(args["query"]).replace(chr(34), "")}"'
            else:
                params["$orderby"] = "receivedDateTime desc"
            body = get("/me/mailFolders/inbox/messages", params)
            return truncate(
                json.dumps(
                    [
                        {
                            "id": m.get("id"),
                            "subject": m.get("subject"),
                            "from": _who(m.get("from")),
                            "received": m.get("receivedDateTime"),
                            "preview": m.get("bodyPreview"),
                        }
                        for m in body.get("value") or []
                    ]
                )
            )

        def read_message(args: dict) -> str:
            m = get(f"/me/messages/{quote(str(args['id']), safe='')}")
            body = m.get("body") or {}
            text = (
                html_to_markdown(body.get("content"))
                if body.get("contentType") == "html"
                else str(body.get("content") or "")
            )
            return truncate(
                json.dumps({"subject": m.get("subject"), "from": _who(m.get("from")), "body": text})
            )

        def search_files(args: dict) -> str:
            q = str(args["query"]).replace("'", "''")
            body = get(f"/me/drive/root/search(q='{q}')", {"$top": 25})
            return truncate(
                json.dumps(
                    [
                        {"name": f.get("name"), "url": f.get("webUrl")}
                        for f in body.get("value") or []
                    ]
                )
            )

        return [
            ToolSpec(
                name="outlook_list_messages",
                description="List or search the user's Outlook inbox.",
                parameters={
                    "type": "object",
                    "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
                },
                handler=list_messages,
                permissions=READ_PERMISSIONS,
            ),
            ToolSpec(
                name="outlook_read_message",
                description="Read one Outlook message by id.",
                parameters={
                    "type": "object",
                    "properties": {"id": {"type": "string"}},
                    "required": ["id"],
                },
                handler=read_message,
                permissions=READ_PERMISSIONS,
            ),
            ToolSpec(
                name="onedrive_search",
                description="Search the user's OneDrive by file name and content.",
                parameters={
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
                handler=search_files,
                permissions=READ_PERMISSIONS,
            ),
        ]

    async def fetch_updates(
        self, access_token: str, account: ConnectedAccount, since: datetime | None
    ) -> list[IncomingUpdate]:
        since = since or datetime.now(timezone.utc) - timedelta(days=1)
        stamp = since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        async with http.async_client() as client:
            response = await client.get(
                f"{GRAPH}/me/mailFolders/inbox/messages",
                headers={"Authorization": f"Bearer {access_token}"},
                params={
                    "$filter": f"receivedDateTime ge {stamp}",
                    "$orderby": "receivedDateTime desc",
                    "$top": 50,
                    "$select": "id,subject,from,receivedDateTime",
                },
            )
        response.raise_for_status()
        return [
            IncomingUpdate(
                external_id=f"outlook:{m['id']}",
                event_type="message.received",
                summary=f"{_who(m.get('from'))}: {m.get('subject') or ''}",
                payload={"message": m["id"]},
            )
            for m in response.json().get("value") or []
            if m.get("id")
        ]


async def _graph(token: str, method: str, path_or_url: str, **kw: Any) -> Any:
    url = path_or_url if path_or_url.startswith(f"{GRAPH}/") else f"{GRAPH}{path_or_url}"
    return await workspace.call("Microsoft 365", method, url, token, **kw)


def _page(cursor: str | None) -> str | None:
    return cursor if cursor and cursor.startswith(f"{GRAPH}/") else None


def _message_item(m: dict) -> Item:
    return Item(
        id=str(m.get("id")),
        title=str(m.get("subject") or "(no subject)"),
        kind="message",
        subtitle=(m.get("bodyPreview") or None),
        url=m.get("webLink"),
        updated_at=m.get("receivedDateTime") or m.get("sentDateTime"),
        author=_who(m.get("from")) or None,
        unread=m.get("isRead") is False,
    )


def _recipients(text: str) -> list[dict]:
    addresses = [a.strip() for a in text.replace(";", ",").split(",") if a.strip()]
    for address in addresses:
        if "@" not in address or " " in address:
            raise WorkspaceError(400, f"{address!r} isn't an email address")
    return [{"emailAddress": {"address": a}} for a in addresses]


def _utc(value: str, field: str) -> str:
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise WorkspaceError(400, f"'{field}' isn't a date and time") from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


class OutlookWorkspace:
    async def list_items(
        self,
        access_token: str,
        account: ConnectedAccount,
        collection: str,
        parent: str | None,
        query: str | None,
        cursor: str | None,
    ) -> Listing:
        select = "id,subject,from,receivedDateTime,sentDateTime,bodyPreview,isRead,webLink"
        if collection in ("inbox", "sent"):
            folder = "inbox" if collection == "inbox" else "sentitems"
            params: dict[str, Any] | None = {"$top": 25, "$select": select}
            if _page(cursor):
                params = None
            elif query:
                assert params is not None
                params["$search"] = f'"{query.replace(chr(34), "")}"'
            else:
                assert params is not None
                params["$orderby"] = (
                    "receivedDateTime desc" if collection == "inbox" else "sentDateTime desc"
                )
            body = await _graph(
                access_token,
                "GET",
                _page(cursor) or f"/me/mailFolders/{folder}/messages",
                params=params,
            )
            return Listing([_message_item(m) for m in body.get("value") or []], _next(body))
        if collection == "calendar":
            now = datetime.now(timezone.utc)
            params = (
                None
                if _page(cursor)
                else {
                    "startDateTime": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "endDateTime": (now + timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "$orderby": "start/dateTime",
                    "$top": 50,
                    "$select": "id,subject,start,end,location,organizer,webLink,isOnlineMeeting",
                }
            )
            body = await _graph(
                access_token, "GET", _page(cursor) or "/me/calendarView", params=params
            )
            items = [
                Item(
                    id=str(e.get("id")),
                    title=str(e.get("subject") or "(no subject)"),
                    kind="event",
                    subtitle=" · ".join(
                        p
                        for p in (
                            (e.get("location") or {}).get("displayName"),
                            _who(e.get("organizer")),
                        )
                        if p
                    )
                    or None,
                    url=e.get("webLink"),
                    updated_at=_when(e.get("start")),
                )
                for e in body.get("value") or []
            ]
            return Listing(items, _next(body))
        raise WorkspaceError(404, f"no collection {collection!r}")

    async def get_item(
        self, access_token: str, account: ConnectedAccount, kind: str, item_id: str
    ) -> ItemDetail:
        safe = quote(item_id, safe="")
        if kind == "message":
            m = await _graph(access_token, "GET", f"/me/messages/{safe}")
            body = m.get("body") or {}
            return ItemDetail(
                id=item_id,
                kind="message",
                title=str(m.get("subject") or "(no subject)"),
                body=html_to_markdown(body.get("content"))
                if body.get("contentType") == "html"
                else str(body.get("content") or ""),
                url=m.get("webLink"),
                facts=[
                    (k, v)
                    for k, v in (
                        ("from", _who(m.get("from"))),
                        ("to", _addresses(m.get("toRecipients"))),
                        ("created_at", m.get("receivedDateTime") or m.get("sentDateTime")),
                    )
                    if v
                ],
            )
        if kind == "event":
            e = await _graph(access_token, "GET", f"/me/events/{safe}")
            body = e.get("body") or {}
            return ItemDetail(
                id=item_id,
                kind="event",
                title=str(e.get("subject") or "(no subject)"),
                body=html_to_markdown(body.get("content"))
                if body.get("contentType") == "html"
                else str(body.get("content") or ""),
                url=e.get("webLink"),
                facts=[
                    (k, str(v))
                    for k, v in (
                        ("start", _when(e.get("start"))),
                        ("end", _when(e.get("end"))),
                        ("location", (e.get("location") or {}).get("displayName")),
                        ("from", _who(e.get("organizer"))),
                    )
                    if v
                ],
            )
        raise WorkspaceError(404, "no such item")

    async def run_action(
        self,
        access_token: str,
        account: ConnectedAccount,
        action: str,
        target: str | None,
        values: dict,
    ) -> ActionResult:
        if action == "send_mail":
            to, subject, text = require(values, "to", "subject", "body")
            await _graph(
                access_token,
                "POST",
                "/me/sendMail",
                json={
                    "message": {
                        "subject": subject,
                        "body": {"contentType": "Text", "content": text},
                        "toRecipients": _recipients(to),
                    },
                    "saveToSentItems": True,
                },
            )
            return ActionResult(("ההודעה נשלחה.", "The message was sent."))
        if action == "reply":
            if not target:
                raise WorkspaceError(400, "pick a message first")
            (text,) = require(values, "text")
            await _graph(
                access_token,
                "POST",
                f"/me/messages/{quote(target, safe='')}/reply",
                json={"comment": text},
            )
            return ActionResult(("התשובה נשלחה.", "The reply was sent."), target, "message")
        if action == "new_event":
            subject, start, end = require(values, "subject", "start", "end")
            event: dict[str, Any] = {
                "subject": subject,
                "start": {"dateTime": _utc(start, "start"), "timeZone": "UTC"},
                "end": {"dateTime": _utc(end, "end"), "timeZone": "UTC"},
            }
            if str(values.get("location") or "").strip():
                event["location"] = {"displayName": str(values["location"]).strip()}
            body = await _graph(access_token, "POST", "/me/events", json=event)
            return ActionResult(
                ("האירוע נוסף ליומן.", "The event was added to the calendar."),
                item_id=str(body.get("id")) if body.get("id") else None,
                item_kind="event" if body.get("id") else None,
                url=body.get("webLink"),
            )
        raise WorkspaceError(404, f"no action {action!r}")

    async def home_url(self, access_token: str, account: ConnectedAccount) -> str | None:
        if account.config.get("kind") == "work":
            return "https://outlook.office.com/mail/"
        return "https://outlook.live.com/mail/"


def _file_item(f: dict) -> Item:
    folder = "folder" in f
    modified_by = ((f.get("lastModifiedBy") or {}).get("user") or {}).get("displayName")
    return Item(
        id=str(f.get("id")),
        title=str(f.get("name") or ""),
        kind="folder" if folder else "file",
        subtitle=" · ".join(
            p for p in (_size(f.get("size")) if not folder else None, modified_by) if p
        )
        or None,
        url=f.get("webUrl"),
        updated_at=f.get("lastModifiedDateTime"),
        opens="folder" if folder else None,
    )


class OneDriveWorkspace:
    async def list_items(
        self,
        access_token: str,
        account: ConnectedAccount,
        collection: str,
        parent: str | None,
        query: str | None,
        cursor: str | None,
    ) -> Listing:
        if _page(cursor):
            body = await _graph(access_token, "GET", str(_page(cursor)))
        elif collection == "files" and query:
            q = query.replace("'", "''")
            body = await _graph(
                access_token, "GET", f"/me/drive/root/search(q='{quote(q)}')", params={"$top": 25}
            )
        elif collection == "files":
            body = await _graph(access_token, "GET", "/me/drive/root/children", params={"$top": 50})
        elif collection == "recent":
            body = await _graph(access_token, "GET", "/me/drive/recent", params={"$top": 25})
        elif collection == "folder":
            if not parent:
                raise WorkspaceError(400, "pick a folder first")
            body = await _graph(
                access_token,
                "GET",
                f"/me/drive/items/{quote(parent, safe='')}/children",
                params={"$top": 50},
            )
        else:
            raise WorkspaceError(404, f"no collection {collection!r}")
        items = [_file_item(f) for f in body.get("value") or [] if f.get("id")]
        if collection != "recent":
            items.sort(key=lambda i: (i.kind != "folder", i.title.lower()))
        return Listing(items, _next(body))

    async def get_item(
        self, access_token: str, account: ConnectedAccount, kind: str, item_id: str
    ) -> ItemDetail:
        if kind != "file":
            raise WorkspaceError(404, "no such file")
        f = await _graph(access_token, "GET", f"/me/drive/items/{quote(item_id, safe='')}")
        return ItemDetail(
            id=item_id,
            kind="file",
            title=str(f.get("name") or ""),
            body="",
            url=f.get("webUrl"),
            facts=[
                (k, str(v))
                for k, v in (
                    ("size", _size(f.get("size"))),
                    (
                        "updated_by",
                        ((f.get("lastModifiedBy") or {}).get("user") or {}).get("displayName"),
                    ),
                    ("updated_at", f.get("lastModifiedDateTime")),
                    ("created_at", f.get("createdDateTime")),
                )
                if v
            ],
        )

    async def run_action(
        self,
        access_token: str,
        account: ConnectedAccount,
        action: str,
        target: str | None,
        values: dict,
    ) -> ActionResult:
        if action != "new_text_file":
            raise WorkspaceError(404, f"no action {action!r}")
        name, text = require(values, "name", "text")
        if "/" in name or "\\" in name or name.startswith("."):
            raise WorkspaceError(400, "the file name can't hold / or \\ or start with a dot")
        if "." not in name:
            name = f"{name}.txt"
        where = f"/me/drive/items/{quote(target, safe='')}:" if target else "/me/drive/root:"
        body = await _graph(
            access_token,
            "PUT",
            f"{where}/{quote(name, safe='')}:/content?@microsoft.graph.conflictBehavior=rename",
            headers={"Content-Type": "text/plain; charset=utf-8"},
            content=text.encode(),
        )
        return ActionResult(
            ("הקובץ נוצר.", "The file was created."),
            item_id=str(body.get("id")) if body.get("id") else None,
            item_kind="file" if body.get("id") else None,
            url=body.get("webUrl"),
        )

    async def home_url(self, access_token: str, account: ConnectedAccount) -> str | None:
        drive = await _graph(access_token, "GET", "/me/drive", params={"$select": "webUrl"})
        url = drive.get("webUrl")
        return str(url) if url else None


class TeamsWorkspace:
    async def list_items(
        self,
        access_token: str,
        account: ConnectedAccount,
        collection: str,
        parent: str | None,
        query: str | None,
        cursor: str | None,
    ) -> Listing:
        if collection != "chats":
            raise WorkspaceError(404, f"no collection {collection!r}")
        body = await _graph(
            access_token,
            "GET",
            _page(cursor) or "/me/chats",
            params=None if _page(cursor) else {"$top": 50, "$expand": "lastMessagePreview"},
        )
        items = []
        for c in body.get("value") or []:
            preview = c.get("lastMessagePreview") or {}
            text = html_to_markdown((preview.get("body") or {}).get("content"))[:140]
            sender = ((preview.get("from") or {}).get("user") or {}).get("displayName")
            items.append(
                Item(
                    id=str(c.get("id")),
                    title=str(c.get("topic") or sender or "Chat"),
                    kind="chat",
                    subtitle=text or None,
                    url=c.get("webUrl"),
                    updated_at=preview.get("createdDateTime") or c.get("lastUpdatedDateTime"),
                )
            )
        return Listing(items, _next(body))

    async def get_item(
        self, access_token: str, account: ConnectedAccount, kind: str, item_id: str
    ) -> ItemDetail:
        if kind != "chat":
            raise WorkspaceError(404, "no such chat")
        safe = quote(item_id, safe="")
        chat = await _graph(access_token, "GET", f"/me/chats/{safe}")
        messages = await _graph(
            access_token, "GET", f"/me/chats/{safe}/messages", params={"$top": 40}
        )
        comments = [
            Comment(
                id=str(m.get("id")),
                author=str(((m.get("from") or {}).get("user") or {}).get("displayName") or ""),
                at=m.get("createdDateTime"),
                body=html_to_markdown((m.get("body") or {}).get("content"))
                if (m.get("body") or {}).get("contentType") == "html"
                else str((m.get("body") or {}).get("content") or ""),
            )
            for m in reversed(messages.get("value") or [])
            if m.get("messageType") in (None, "message")
        ]
        return ItemDetail(
            id=item_id,
            kind="chat",
            title=str(chat.get("topic") or "Chat"),
            url=chat.get("webUrl"),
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
        if action != "post" or not target:
            raise WorkspaceError(400, f"can't run {action!r} here")
        (text,) = require(values, "text")
        await _graph(
            access_token,
            "POST",
            f"/me/chats/{quote(target, safe='')}/messages",
            json={"body": {"contentType": "text", "content": text}},
        )
        return ActionResult(("ההודעה נשלחה.", "The message was sent."), target, "chat")

    async def home_url(self, access_token: str, account: ConnectedAccount) -> str | None:
        return "https://teams.microsoft.com/"


GRAPH_APP_ID = "00000003-0000-0000-c000-000000000000"


def setup_script(redirect_uris: list[str], org_only: bool, name: str = "SwarmForge") -> str:
    """A script that makes the Entra app with Azure's own CLI (`az`), for
    Azure Cloud Shell: the redirect addresses, the Graph permissions
    (looked up by name, so no ids are typed here), and a client secret.

    `org_only`: an org's own app, for its own tenant only, whose admin
    consent the script also grants (the person running it must be allowed
    to). Otherwise the system's app, for work and personal accounts."""
    scopes = " ".join(scopes_for(True))
    uris = " ".join(f'"{u}"' for u in redirect_uris)
    lines = [
        "# Run in Azure Cloud Shell (Bash), or wherever `az login` was done.",
        "set -e",
        f"GRAPH={GRAPH_APP_ID}",
        f'APP_ID=$(az ad app create --display-name "{name}" --web-redirect-uris {uris} '
        "--query appId -o tsv)",
    ]
    if not org_only:
        lines += [
            "# Personal Microsoft accounts need version 2 access tokens.",
            'az ad app update --id "$APP_ID" --set api.requestedAccessTokenVersion=2',
            'az ad app update --id "$APP_ID" --sign-in-audience AzureADandPersonalMicrosoftAccount',
        ]
    lines += [
        f"for P in {scopes}; do",
        '  ID=$(az ad sp show --id "$GRAPH" --query "oauth2PermissionScopes[?value==\'$P\'].id '
        '| [0]" -o tsv)',
        '  az ad app permission add --id "$APP_ID" --api "$GRAPH" --api-permissions "$ID=Scope"',
        "done",
    ]
    if org_only:
        lines += [
            "# Approve the permissions for everyone in this tenant.",
            'az ad sp create --id "$APP_ID" >/dev/null',
            'az ad app permission admin-consent --id "$APP_ID"',
        ]
    lines += [
        'SECRET=$(az ad app credential reset --id "$APP_ID" --display-name swarmforge '
        "--years 1 --query password -o tsv)",
        'echo "Client ID:     $APP_ID"',
        'echo "Client secret: $SECRET"',
    ]
    if org_only:
        lines.append('echo "Tenant ID:     $(az account show --query tenantId -o tsv)"')
    return "\n".join(lines) + "\n"
