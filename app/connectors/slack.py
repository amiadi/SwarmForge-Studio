"""A thin Slack Web API client plus inbound-request signature check.

`SlackConnector` wraps one org's stored bot token (see
`app.api.models.Connection`, kind="slack") — same reasoning as the
GitHub connector: each org's own token is what gets used and
rate-limited.
"""

import hashlib
import hmac
import time

import httpx

SLACK_API_BASE = "https://slack.com/api"


def verify_slack_signature(
    body: bytes,
    timestamp_header: str | None,
    signature_header: str | None,
    signing_secret: str,
    max_age_seconds: int = 300,
) -> bool:
    """Checks a Slack request's `X-Slack-Signature` header per Slack's
    "Verifying requests from Slack" scheme: HMAC-SHA256 of
    `v0:{timestamp}:{raw body}`, keyed by the app's signing secret,
    prefixed `v0=`. Also rejects a stale timestamp (replay protection) —
    Slack itself recommends 5 minutes.
    """
    if not timestamp_header or not signature_header:
        return False
    try:
        timestamp = int(timestamp_header)
    except ValueError:
        return False
    if abs(time.time() - timestamp) > max_age_seconds:
        return False

    basestring = b"v0:" + timestamp_header.encode() + b":" + body
    expected = hmac.new(signing_secret.encode(), basestring, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"v0={expected}", signature_header)


class SlackConnector:
    def __init__(self, bot_token: str, api_base: str = SLACK_API_BASE) -> None:
        self._bot_token = bot_token
        self._api_base = api_base

    async def post_message(self, channel: str, text: str) -> dict:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{self._api_base}/chat.postMessage",
                headers={"Authorization": f"Bearer {self._bot_token}"},
                json={"channel": channel, "text": text},
            )
            response.raise_for_status()
            body = response.json()
            if not body.get("ok"):
                raise RuntimeError(f"Slack API error: {body.get('error', 'unknown')}")
            return body
