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
Grafana can email only when its own mail server is set up
(`SWARMFORGE_GRAFANA_EMAIL_ENABLED`); Slack and webhooks always work.
"""

from __future__ import annotations

import time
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

    async def recipients(self) -> dict[str, Any]:
        mine = [p for p in await self._contact_points() if p.get("name") == CONTACT_POINT]
        emails: list[str] = []
        slack = webhook = False
        for point in mine:
            kind = point.get("type")
            settings = point.get("settings") or {}
            if kind == "email":
                emails += [
                    a.strip()
                    for a in str(settings.get("addresses", "")).replace(",", ";").split(";")
                    if a.strip()
                ]
            elif kind == "slack":
                slack = True
            elif kind == "webhook":
                webhook = True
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
    ) -> dict[str, Any]:
        """Replaces who gets the alerts. A webhook given as None is
        removed unless `keep_*` says to leave the one already set."""
        if emails and not self.settings.grafana_email_enabled:
            raise ValueError(
                "Grafana has no mail server, so it can't email alerts; use a Slack webhook or "
                "a webhook, or set up Grafana's mail (SWARMFORGE_GRAFANA_EMAIL_ENABLED)"
            )
        if (
            not emails
            and not slack_webhook_url
            and not webhook_url
            and not (keep_slack or keep_webhook)
        ):
            raise ValueError("give at least one recipient")
        existing = [p for p in await self._contact_points() if p.get("name") == CONTACT_POINT]
        by_type: dict[str, dict] = {}
        for point in existing:
            by_type.setdefault(str(point.get("type")), point)

        wanted: dict[str, dict | None] = {
            "email": {"addresses": ";".join(emails), "singleEmail": False} if emails else None,
            "slack": {"url": slack_webhook_url} if slack_webhook_url else None,
            "webhook": {"url": webhook_url} if webhook_url else None,
        }
        if keep_slack and not slack_webhook_url and "slack" in by_type:
            wanted.pop("slack")
        if keep_webhook and not webhook_url and "webhook" in by_type:
            wanted.pop("webhook")

        # Add before removing, so the contact point never disappears.
        for kind, settings in wanted.items():
            if settings is None:
                continue
            body = {"name": CONTACT_POINT, "type": kind, "settings": settings}
            current = by_type.get(kind)
            if current:
                await self._call(
                    "PUT", f"/api/v1/provisioning/contact-points/{current['uid']}", body
                )
            else:
                await self._call("POST", "/api/v1/provisioning/contact-points", body)

        _, policy = await self._call("GET", "/api/v1/provisioning/policies")
        policy = dict(policy or {})
        if policy.get("receiver") != CONTACT_POINT:
            policy["receiver"] = CONTACT_POINT
            policy.setdefault("group_by", ["grafana_folder", "alertname"])
            await self._call("PUT", "/api/v1/provisioning/policies", policy)

        for kind, settings in wanted.items():
            if settings is None and kind in by_type:
                await self._call(
                    "DELETE", f"/api/v1/provisioning/contact-points/{by_type[kind]['uid']}"
                )
        return await self.recipients()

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
