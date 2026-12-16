"""Unit tests for deploy/ensure_login_app.py's request-building logic —
verified by hand against a real, running Zitadel instance (create, then
re-run to confirm it updates the existing app instead of duplicating it,
then a real browser PKCE login using the resulting client_id). These
tests pin down the exact request shapes and app settings that live run
confirmed were necessary (role assertion, JWT access tokens) so a future
change can't silently drop one of them without a test catching it.
"""

from unittest.mock import MagicMock, patch

from deploy import ensure_login_app as login_app


def _fake_response(json_body: dict, status_code: int = 200) -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = json_body
    response.content = b"{}"
    return response


@patch("httpx.request")
def test_find_project_id_searches_by_exact_name(mock_request):
    mock_request.return_value = _fake_response({"result": [{"id": "project-1"}]})

    project_id = login_app.find_project_id("pat", "SwarmForge Studio API")

    assert project_id == "project-1"
    method, url = mock_request.call_args.args
    assert method == "POST"
    assert url.endswith("/management/v1/projects/_search")
    query = mock_request.call_args.kwargs["json"]["queries"][0]["nameQuery"]
    assert query == {"name": "SwarmForge Studio API", "method": "TEXT_QUERY_METHOD_EQUALS"}


@patch("httpx.request")
def test_find_app_id_returns_none_when_not_found(mock_request):
    mock_request.return_value = _fake_response({"result": []})

    assert login_app.find_app_id("pat", "project-1", "SwarmForge Sample App") is None


@patch("httpx.request")
def test_create_app_registers_a_public_pkce_client_with_role_assertion(mock_request):
    mock_request.return_value = _fake_response(
        {"appId": "app-1", "clientId": "client-1"}
    )

    client_id = login_app.create_app(
        "pat", "project-1", "SwarmForge Sample App", ["localhost", "192.168.1.50"]
    )

    assert client_id == "client-1"
    method, url = mock_request.call_args.args
    assert method == "POST"
    assert url.endswith("/management/v1/projects/project-1/apps/oidc")

    body = mock_request.call_args.kwargs["json"]
    assert body["appType"] == "OIDC_APP_TYPE_USER_AGENT"
    assert body["authMethodType"] == "OIDC_AUTH_METHOD_TYPE_NONE"
    assert body["grantTypes"] == ["OIDC_GRANT_TYPE_AUTHORIZATION_CODE"]
    assert body["responseTypes"] == ["OIDC_RESPONSE_TYPE_CODE"]
    # Without these two, Zitadel computes the role grant but leaves it out
    # of the token itself (confirmed live: 403 "has frozenset()" even
    # though the user genuinely had the role).
    assert body["accessTokenType"] == "OIDC_TOKEN_TYPE_JWT"
    assert body["accessTokenRoleAssertion"] is True
    assert body["idTokenRoleAssertion"] is True
    assert body["redirectUris"] == [
        "http://localhost:8000/admin/deployment",
        "http://localhost:8000/app/callback",
        "http://192.168.1.50:8000/admin/deployment",
        "http://192.168.1.50:8000/app/callback",
    ]
    # The web interface at /app/ signs in with this app on the dev stack.
    assert body["postLogoutRedirectUris"] == [
        "http://localhost:8000/admin/deployment",
        "http://localhost:8000/app/",
        "http://192.168.1.50:8000/admin/deployment",
        "http://192.168.1.50:8000/app/",
    ]


@patch("httpx.request")
def test_update_redirect_uris_patches_the_existing_app(mock_request):
    mock_request.return_value = _fake_response({})

    login_app.update_redirect_uris("pat", "project-1", "app-1", ["my.host"])

    method, url = mock_request.call_args.args
    assert method == "PUT"
    assert url.endswith("/management/v1/projects/project-1/apps/app-1/oidc_config")
    body = mock_request.call_args.kwargs["json"]
    assert body["redirectUris"] == [
        "http://my.host:8000/admin/deployment",
        "http://my.host:8000/app/callback",
    ]
    assert body["postLogoutRedirectUris"][-1] == "http://my.host:8000/app/"
    assert body["accessTokenRoleAssertion"] is True


@patch("httpx.request")
def test_get_client_id_reads_from_the_existing_app(mock_request):
    mock_request.return_value = _fake_response(
        {"app": {"oidcConfig": {"clientId": "client-9"}}}
    )

    assert login_app.get_client_id("pat", "project-1", "app-1") == "client-9"
