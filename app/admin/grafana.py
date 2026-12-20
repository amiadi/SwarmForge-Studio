"""Grafana, for the system admin API: whether monitoring works (Grafana
and its data sources: Prometheus, Loki, Tempo), the alert rules and
which are firing, who gets the alerts, and a few named charts.

**Credential.** The token of a Grafana service account with the Admin
role, in the file `SWARMFORGE_GRAFANA_TOKEN_PATH`
(deploy/ensure_grafana_access.py), and Grafana's address inside the
deployment, `SWARMFORGE_GRAFANA_API_URL` (http://grafana:3000). Without
them these answer 501.

**Alert recipients.** The ten alert rules (deploy/helm/swarmforge/files/
observability/grafana-alerts.yml) go to Grafana's default notification
policy. `set_recipients` keeps one contact point named
"SwarmForge alert recipients", with one integration per email list,
Slack webhook or plain webhook, and points the default policy at it.
Emails go one of two ways. When a system admin gave SwarmForge the
system mail server (app/api/alert_mail.py), the contact point gets a
webhook to SwarmForge's own API, which emails each alert through it: set
from the page, live. Otherwise Grafana emails them itself, when the
installer gave it a mail server (`SWARMFORGE_GRAFANA_EMAIL_ENABLED`).
With both, Grafana's own mail is the backup for the one alert that
SwarmForge can't send, "API: no metrics arriving": a second contact
point and a route for it. Slack and webhooks always work.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx

from app.admin.common import (
    AdminNotConfigured,
    AdminNotFound,
    UpstreamError,
    error_message,
    read_token,
)
from app.api.config import Settings

SERVICE = "Grafana"
CONTACT_POINT = "SwarmForge alert recipients"
BACKUP_POINT = "SwarmForge alert backup (Grafana mail)"
# The alert SwarmForge can't email when its API is the thing that's down.
API_DOWN_ALERT = "API: no metrics arriving"
RELAY_PATH = "/v1/alerts/grafana"
ALERT_FOLDER = "SwarmForge"
DATASOURCES = ("prometheus", "loki", "tempo")
_TIMEOUT = 15.0

_RUNS_FINISHED = "swarmforge_runs_finished_total"
_API_REQUESTS = 'http_server_request_duration_seconds_count{service_name="swarmforge-api"}'
# Charts by name, so the admin UI never sends a query of its own.
SERIES: dict[str, tuple[str, str]] = {
    "runs_started": (
        "Runs started per minute",
        "sum(rate(swarmforge_runs_started_total[5m])) * 60",
    ),
    "runs_failed": (
        "Runs failed per minute",
        f'sum(rate({_RUNS_FINISHED}{{status="failed"}}[5m])) * 60',
    ),
    "model_latency_p95": (
        "Model turn time, 95th percentile (seconds)",
        "histogram_quantile(0.95, sum by (le) "
        "(rate(swarmforge_agent_turn_duration_seconds_bucket[5m])))",
    ),
    "llm_tokens": (
        "Model tokens per minute",
        "sum(rate(swarmforge_llm_tokens_total[5m])) * 60",
    ),
    "api_requests": (
        "API requests per minute",
        f"sum(rate({_API_REQUESTS}[5m])) * 60",
    ),
    "api_errors": (
        "API server errors per minute",
        'sum(rate(http_server_request_duration_seconds_count{service_name="swarmforge-api",'
        'http_response_status_code=~"5.."}[5m])) * 60',
    ),
    "tool_timeouts": (
        "Tool calls timing out per minute",
        'sum(rate(swarmforge_tool_call_duration_seconds_count{outcome="timeout"}[5m])) * 60',
    ),
}


@dataclass(frozen=True)
class Relay:
    """SwarmForge's own alert email endpoint, as Grafana calls it."""

    url: str
    token: str
    # The contact point integration that calls it, when there is one.
    uid: str | None = None


def _is_relay(point: dict, relay_uid: str | None) -> bool:
    if point.get("type") != "webhook":
        return False
    if relay_uid and point.get("uid") == relay_uid:
        return True
    return str((point.get("settings") or {}).get("url", "")).rstrip("/").endswith(RELAY_PATH)


def _addresses(settings: dict) -> list[str]:
    return [
        a.strip()
        for a in str(settings.get("addresses", "")).replace(",", ";").split(";")
        if a.strip()
    ]


def _backup_route(route: dict) -> bool:
    """One of the two routes set_recipients adds for the API-down alert."""
    matchers = route.get("object_matchers") or []
    return route.get("receiver") in (BACKUP_POINT, CONTACT_POINT) and matchers == [
        ["alertname", "=", API_DOWN_ALERT]
    ]


def configured(settings: Settings) -> bool:
    return bool(settings.grafana_api_url and settings.grafana_token_path)


class GrafanaAdmin:
    """`transport` is for tests."""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self._transport = transport

    def _base(self) -> str:
        if not self.settings.grafana_api_url:
            raise AdminNotConfigured(
                "Grafana isn't connected to this server (SWARMFORGE_GRAFANA_API_URL is not set)"
            )
        return self.settings.grafana_api_url.rstrip("/")

    async def _call(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        params: dict | None = None,
        ok: tuple[int, ...] = (),
        auth: bool = True,
    ) -> tuple[int, Any]:
        base = self._base()
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if auth:
            token = read_token(
                self.settings.grafana_token_path,
                "SWARMFORGE_GRAFANA_TOKEN_PATH",
                "Grafana's settings",
            )
            headers["Authorization"] = f"Bearer {token}"
            # Kept editable in Grafana's own pages too.
            headers["X-Disable-Provenance"] = "true"
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT, transport=self._transport) as client:
                response = await client.request(
                    method, f"{base}{path}", headers=headers, json=body, params=params
                )
        except httpx.HTTPError as exc:
            raise UpstreamError(SERVICE, 0, f"can't be reached: {type(exc).__name__}") from exc
        if response.status_code >= 400 and response.status_code not in ok:
            raise UpstreamError(SERVICE, response.status_code, error_message(response, SERVICE))
        if not response.content:
            return response.status_code, None
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, None

    # --- health -------------------------------------------------------------

    async def health(self) -> dict[str, Any]:
        """Grafana itself and each data source."""
        result: dict[str, Any] = {"grafana": "unavailable", "version": None, "datasources": {}}
        try:
            _, body = await self._call("GET", "/api/health", auth=False)
        except UpstreamError:
            return result
        result["grafana"] = "ok" if (body or {}).get("database") == "ok" else "degraded"
        result["version"] = (body or {}).get("version")
        for uid in DATASOURCES:
            try:
                status, health = await self._call(
                    "GET", f"/api/datasources/uid/{uid}/health", ok=(400, 404, 500, 502)
                )
            except UpstreamError as exc:
                result["datasources"][uid] = {"status": "unavailable", "message": str(exc)}
                continue
            health = health or {}
            if status == 404:
                result["datasources"][uid] = {"status": "missing", "message": None}
            else:
                result["datasources"][uid] = {
                    "status": "ok" if str(health.get("status", "")).upper() == "OK" else "error",
                    "message": (health.get("message") or "")[:300] or None,
                }
        return result

    # --- alerts -------------------------------------------------------------

    async def alerts(self) -> list[dict[str, Any]]:
        """The alert rules with whether each is firing now."""
        _, rules = await self._call("GET", "/api/v1/provisioning/alert-rules")
        _, active = await self._call("GET", "/api/alertmanager/grafana/api/v2/alerts")
        firing: dict[str, str] = {}
        for alert in active or []:
            name = (alert.get("labels") or {}).get("alertname")
            state = (alert.get("status") or {}).get("state")
            if name and state == "active":
                firing[name] = alert.get("startsAt") or ""
        result = []
        for rule in rules or []:
            title = rule.get("title") or ""
            result.append(
                {
                    "uid": rule.get("uid") or "",
                    "title": title,
                    "severity": (rule.get("labels") or {}).get("severity"),
                    "summary": (rule.get("annotations") or {}).get("description"),
                    "paused": bool(rule.get("isPaused")),
                    "firing": title in firing,
                    "firing_since": firing.get(title) or None,
                }
            )
        return sorted(result, key=lambda r: (not r["firing"], r["title"]))

    async def pause_alert(self, uid: str, paused: bool) -> dict[str, Any]:
        status, rule = await self._call("GET", f"/api/v1/provisioning/alert-rules/{uid}", ok=(404,))
        if status == 404 or not rule:
            raise AdminNotFound(f"no alert rule with uid {uid!r}")
        if bool(rule.get("isPaused")) != paused:
            rule["isPaused"] = paused
            await self._call("PUT", f"/api/v1/provisioning/alert-rules/{uid}", rule)
        return {"uid": uid, "title": rule.get("title") or "", "paused": paused}

    # --- recipients ----------------------------------------------------------

    async def _contact_points(self) -> list[dict]:
        _, points = await self._call("GET", "/api/v1/provisioning/contact-points")
        return list(points or [])

    async def recipients(self, relay_uid: str | None = None) -> dict[str, Any]:
        points = await self._contact_points()
        mine = [p for p in points if p.get("name") == CONTACT_POINT]
        emails: list[str] = []
        slack = webhook = relay = False
        for point in mine:
            kind = point.get("type")
            settings = point.get("settings") or {}
            if kind == "email":
                emails += _addresses(settings)
            elif kind == "slack":
                slack = True
            elif _is_relay(point, relay_uid):
                relay = True
            elif kind == "webhook":
                webhook = True
        backup = any(p.get("name") == BACKUP_POINT for p in points)
        _, policy = await self._call("GET", "/api/v1/provisioning/policies")
        receiver = (policy or {}).get("receiver")
        delivery = await self._delivery()
        return {
            "emails": emails,
            # Webhook addresses hold secrets: only whether one is set.
            "slack_webhook_set": slack,
            "webhook_set": webhook,
            "in_use": receiver == CONTACT_POINT,
            "default_receiver": receiver,
            "email_enabled": self.settings.grafana_email_enabled,
            "last_delivery": delivery,
            # SwarmForge emails the alerts (app/api/alert_mail.py).
            "via_swarmforge": relay,
            # Grafana's own mail sends the API-down alert too.
            "backup": backup,
        }

    async def _delivery(self) -> dict[str, Any] | None:
        status, receivers = await self._call(
            "GET", "/api/alertmanager/grafana/config/api/v1/receivers", ok=(404,)
        )
        if status == 404:
            return None
        for receiver in receivers or []:
            if receiver.get("name") != CONTACT_POINT:
                continue
            attempts = [
                i
                for i in receiver.get("integrations") or []
                if not str(i.get("lastNotifyAttempt") or "").startswith("0001")
            ]
            if not attempts:
                return {"at": None, "error": None}
            last = max(attempts, key=lambda i: str(i.get("lastNotifyAttempt")))
            return {
                "at": last.get("lastNotifyAttempt"),
                "error": (last.get("lastNotifyAttemptError") or "")[:300] or None,
            }
        return None

    async def set_recipients(
        self,
        emails: list[str],
        slack_webhook_url: str | None,
        webhook_url: str | None,
        *,
        keep_slack: bool = False,
        keep_webhook: bool = False,
        relay: Relay | None = None,
    ) -> dict[str, Any]:
        """Replaces who gets the alerts. A webhook given as None is
        removed unless `keep_*` says to leave the one already set. Emails
        go through `relay` (SwarmForge) when given, else Grafana's own
        mail. Returns recipients() plus `relay_uid`, the integration that
        calls SwarmForge (None when emails don't go that way)."""
        grafana_mail = self.settings.grafana_email_enabled
        if emails and relay is None and not grafana_mail:
            raise ValueError(
                "alerts can't be emailed yet: give the system mail's password on this page "
                "so SwarmForge sends them, or have the installer give Grafana the system mail; "
                "Slack and webhooks work meanwhile"
            )
        if (
            not emails
            and not slack_webhook_url
            and not webhook_url
            and not (keep_slack or keep_webhook)
        ):
            raise ValueError("give at least one recipient")
        points = await self._contact_points()
        existing = [p for p in points if p.get("name") == CONTACT_POINT]
        by_kind: dict[str, dict] = {}
        for point in existing:
            kind = "relay" if _is_relay(point, relay.uid if relay else None) else point.get("type")
            by_kind.setdefault(str(kind), point)

        via_relay = bool(emails) and relay is not None
        wanted: dict[str, tuple[str, dict] | None] = {
            "email": ("email", {"addresses": ";".join(emails), "singleEmail": False})
            if emails and not via_relay
            else None,
            "relay": (
                "webhook",
                {
                    "url": relay.url,
                    "httpMethod": "POST",
                    "authorization_scheme": "Bearer",
                    "authorization_credentials": relay.token,
                },
            )
            if via_relay and relay is not None
            else None,
            "slack": ("slack", {"url": slack_webhook_url}) if slack_webhook_url else None,
            "webhook": ("webhook", {"url": webhook_url}) if webhook_url else None,
        }
        if keep_slack and not slack_webhook_url and "slack" in by_kind:
            wanted.pop("slack")
        if keep_webhook and not webhook_url and "webhook" in by_kind:
            wanted.pop("webhook")

        # Add before removing, so the contact point never disappears.
        relay_uid: str | None = None
        for kind, spec in wanted.items():
            if spec is None:
                continue
            body = {"name": CONTACT_POINT, "type": spec[0], "settings": spec[1]}
            current = by_kind.get(kind)
            if current:
                await self._call(
                    "PUT", f"/api/v1/provisioning/contact-points/{current['uid']}", body
                )
                uid = current.get("uid")
            else:
                _, made = await self._call("POST", "/api/v1/provisioning/contact-points", body)
                uid = (made or {}).get("uid")
            if kind == "relay":
                relay_uid = str(uid) if uid else None

        backup = via_relay and grafana_mail
        await self._backup(points, emails if backup else [])

        _, policy = await self._call("GET", "/api/v1/provisioning/policies")
        policy = dict(policy or {})
        changed = policy.get("receiver") != CONTACT_POINT
        if changed:
            policy["receiver"] = CONTACT_POINT
            policy.setdefault("group_by", ["grafana_folder", "alertname"])
        routes = [r for r in policy.get("routes") or [] if not _backup_route(r)]
        if backup:
            # The API-down alert to both: Grafana's own mail (works while
            # the API is down) and the usual recipients (Slack, webhooks).
            match = [["alertname", "=", API_DOWN_ALERT]]
            routes = [
                {"receiver": BACKUP_POINT, "object_matchers": match, "continue": True},
                {"receiver": CONTACT_POINT, "object_matchers": match},
                *routes,
            ]
        if changed or routes != list(policy.get("routes") or []):
            policy["routes"] = routes
            await self._call("PUT", "/api/v1/provisioning/policies", policy)

        for kind, spec in wanted.items():
            if spec is None and kind in by_kind:
                await self._call(
                    "DELETE", f"/api/v1/provisioning/contact-points/{by_kind[kind]['uid']}"
                )
        result = await self.recipients(relay_uid)
        result["relay_uid"] = relay_uid
        return result

    async def _backup(self, points: list[dict], emails: list[str]) -> None:
        """The backup contact point: Grafana's own mail, to `emails`, or
        none when empty. The route to it is set by the caller."""
        current = [p for p in points if p.get("name") == BACKUP_POINT]
        if emails:
            body = {
                "name": BACKUP_POINT,
                "type": "email",
                "settings": {"addresses": ";".join(emails), "singleEmail": False},
            }
            if current:
                await self._call(
                    "PUT", f"/api/v1/provisioning/contact-points/{current[0]['uid']}", body
                )
            else:
                await self._call("POST", "/api/v1/provisioning/contact-points", body)
            return
        if current:
            # The policy may still point at it: drop the route first.
            _, policy = await self._call("GET", "/api/v1/provisioning/policies")
            policy = dict(policy or {})
            routes = [r for r in policy.get("routes") or [] if not _backup_route(r)]
            if routes != list(policy.get("routes") or []):
                policy["routes"] = routes
                await self._call("PUT", "/api/v1/provisioning/policies", policy)
            for point in current:
                await self._call("DELETE", f"/api/v1/provisioning/contact-points/{point['uid']}")

    # --- charts ---------------------------------------------------------------

    async def series(self, name: str, minutes: int = 60, step_seconds: int = 60) -> dict:
        if name not in SERIES:
            raise AdminNotFound(f"no chart named {name!r}; one of {', '.join(SERIES)}")
        title, query = SERIES[name]
        end = int(time.time())
        start = end - minutes * 60
        _, body = await self._call(
            "GET",
            "/api/datasources/proxy/uid/prometheus/api/v1/query_range",
            params={"query": query, "start": start, "end": end, "step": step_seconds},
        )
        points: list[tuple[int, float]] = []
        for result in ((body or {}).get("data") or {}).get("result") or []:
            for ts, value in result.get("values") or []:
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    continue
                if number == number:  # not NaN
                    points.append((int(float(ts)), number))
            break
        return {"name": name, "title": title, "step_seconds": step_seconds, "points": points}
