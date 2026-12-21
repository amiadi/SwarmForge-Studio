from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

from app.subscriptions.openai_chatgpt import (
    AUTHORIZATION_ENDPOINT,
    TOKEN_ENDPOINT,
    exchange_code_for_tokens,
    refresh_access_token,
    start_authorization,
)


def test_start_authorization_builds_pkce_request():
    req = start_authorization(
        redirect_uri="http://127.0.0.1:1455/auth/callback",
        agent_name_hint="SwarmForge Studio",
        ext_agent_host_id="swarmforge-local",
    )

    assert req.url.startswith(AUTHORIZATION_ENDPOINT)
    params = parse_qs(urlparse(req.url).query)
    assert params["redirect_uri"] == ["http://127.0.0.1:1455/auth/callback"]
    assert params["code_challenge_method"] == ["S256"]
    assert params["state"] == [req.state]
    assert "chatgpt.tokens.use.direct" in params["scope"][0]
    # a fresh PKCE verifier/state/nonce is generated each call
    req2 = start_authorization(
        redirect_uri="http://127.0.0.1:1455/auth/callback",
        agent_name_hint="SwarmForge Studio",
        ext_agent_host_id="swarmforge-local",
    )
    assert req.state != req2.state
    assert req.pkce.verifier != req2.pkce.verifier


@patch("httpx.post")
def test_exchange_code_for_tokens(mock_post):
    mock_response = MagicMock()
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = {
        "client_id": "issued-client-id",
        "access_token": "access-123",
        "refresh_token": "refresh-123",
        "id_token": "id-123",
        "expires_in": 3600,
        "scope": "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct",
    }
    mock_post.return_value = mock_response

    tokens = exchange_code_for_tokens(
        code="auth-code",
        client_id="dynamic_agent_client",
        code_verifier="verifier",
        redirect_uri="http://127.0.0.1:1455/auth/callback",
    )

    assert tokens.access_token == "access-123"
    assert tokens.has_plan_usage is True
    mock_post.assert_called_once_with(
        TOKEN_ENDPOINT,
        data={
            "grant_type": "authorization_code",
            "client_id": "dynamic_agent_client",
            "code": "auth-code",
            "code_verifier": "verifier",
            "redirect_uri": "http://127.0.0.1:1455/auth/callback",
            "resource": "https://api.openai.com/v1",
        },
    )


@patch("httpx.post")
def test_refresh_access_token(mock_post):
    mock_response = MagicMock()
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = {
        "access_token": "access-456",
        "refresh_token": "refresh-456",
        "expires_in": 3600,
        "scope": "openid",
    }
    mock_post.return_value = mock_response

    tokens = refresh_access_token(refresh_token="refresh-123", client_id="issued-client-id")

    assert tokens.access_token == "access-456"
    assert tokens.has_plan_usage is False
