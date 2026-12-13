"""A thin GitHub REST API client plus inbound-webhook signature check.

`GitHubConnector` wraps one org's stored token (see
`app.api.models.Connection`, kind="github") — it never reads a token
from the environment, the same reasoning as `app.providers.LLMProvider`:
each org's own token is what gets used and rate-limited.
"""

import base64
import hashlib
import hmac

import httpx

GITHUB_API_BASE = "https://api.github.com"


def verify_github_signature(payload: bytes, signature_header: str | None, secret: str) -> bool:
    """Checks a GitHub webhook's `X-Hub-Signature-256` header: GitHub
    signs the raw request body with the webhook's configured secret
    (HMAC-SHA256), prefixed `sha256=`.
    """
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"sha256={expected}", signature_header)


class GitHubConnector:
    def __init__(self, token: str, api_base: str = GITHUB_API_BASE) -> None:
        self._token = token
        self._api_base = api_base

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    async def create_issue(self, repo: str, title: str, body: str) -> dict:
        """`repo` is "owner/name". Returns the created issue's JSON."""
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{self._api_base}/repos/{repo}/issues",
                headers=self._headers(),
                json={"title": title, "body": body},
            )
            response.raise_for_status()
            return response.json()

    async def create_issue_comment(self, repo: str, issue_number: int, body: str) -> dict:
        """Also how you comment on a pull request — GitHub's API treats
        a PR as an issue for commenting purposes.
        """
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{self._api_base}/repos/{repo}/issues/{issue_number}/comments",
                headers=self._headers(),
                json={"body": body},
            )
            response.raise_for_status()
            return response.json()

    async def get_file_contents(self, repo: str, path: str, ref: str | None = None) -> str:
        """Returns the decoded text contents of `path` in `repo`."""
        params = {"ref": ref} if ref else {}
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{self._api_base}/repos/{repo}/contents/{path}",
                headers=self._headers(),
                params=params,
            )
            response.raise_for_status()
            data = response.json()
            return base64.b64decode(data["content"]).decode()
