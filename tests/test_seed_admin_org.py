"""Unit tests for deploy/seed_admin_org.py's request-building logic —
verified by hand against a real, freshly bootstrapped Zitadel instance
(org + admin user creation, project + role creation, role grant, then an
actual browser login as the seeded user); these tests pin down the exact
request shapes that live run confirmed, so a future change can't silently
drift from what Zitadel's API actually expects without a test catching it.
"""

from unittest.mock import MagicMock, patch

import pytest

from deploy import seed_admin_org as seed


def _fake_response(json_body: dict, status_code: int = 200) -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = json_body
    return response


@patch("httpx.request")
def test_create_org_with_admin_sends_the_verified_request_shape(mock_request):
    mock_request.return_value = _fake_response(
        {
            "organizationId": "org-123",
            "createdAdmins": [{"userId": "user-456"}],
        }
    )

    org_id, user_id, password = seed.create_org_with_admin(
        "pat-token", "SwarmForge Platform", "amiadi29@gmail.com", "AMIADI"
    )

    assert org_id == "org-123"
    assert user_id == "user-456"
    assert len(password) > 10
    # Zitadel's default policy: a symbol, a digit, upper and lower case.
    assert any(not c.isalnum() for c in password)
    assert any(c.isdigit() for c in password)
    assert any(c.isupper() for c in password) and any(c.islower() for c in password)

    method, url = mock_request.call_args.args
    kwargs = mock_request.call_args.kwargs
    assert method == "POST"
    assert url.endswith("/v2/organizations")
    assert kwargs["headers"]["Authorization"] == "Bearer pat-token"
    assert "x-zitadel-orgid" not in kwargs["headers"]

    body = kwargs["json"]
    assert body["name"] == "SwarmForge Platform"
    admin = body["admins"][0]["human"]
    assert admin["username"] == "AMIADI"
    assert admin["profile"] == {"givenName": "AMIADI", "familyName": "Admin"}
    assert admin["email"] == {"email": "amiadi29@gmail.com", "isVerified": True}
    assert admin["password"]["password"] == password
    assert admin["password"]["changeRequired"] is True


@patch("httpx.request")
def test_create_org_with_admin_splits_given_and_family_name_from_username(mock_request):
    mock_request.return_value = _fake_response(
        {"organizationId": "org-1", "createdAdmins": [{"userId": "user-1"}]}
    )

    seed.create_org_with_admin("pat", "Org", "e@example.com", "Jane Doe")

    body = mock_request.call_args.kwargs["json"]
    assert body["admins"][0]["human"]["profile"] == {
        "givenName": "Jane",
        "familyName": "Doe",
    }


@patch("httpx.request")
def test_create_project_with_roles_sets_org_header_for_the_new_org(mock_request):
    mock_request.side_effect = [
        _fake_response({"id": "project-1"}),
        _fake_response({}),
        _fake_response({}),
        _fake_response({}),
    ]

    project_id = seed.create_project_with_roles(
        "pat", "org-123", "SwarmForge Studio API", ["admin", "editor", "viewer"]
    )

    assert project_id == "project-1"
    assert mock_request.call_count == 4

    project_call = mock_request.call_args_list[0]
    assert project_call.args == ("POST", seed._zitadel_base_url() + "/management/v1/projects")
    assert project_call.kwargs["headers"]["x-zitadel-orgid"] == "org-123"
    assert project_call.kwargs["json"] == {"name": "SwarmForge Studio API"}

    role_keys = [call.kwargs["json"]["roleKey"] for call in mock_request.call_args_list[1:]]
    assert role_keys == ["admin", "editor", "viewer"]
    for call in mock_request.call_args_list[1:]:
        assert call.kwargs["headers"]["x-zitadel-orgid"] == "org-123"
        assert call.args == (
            "POST",
            f"{seed._zitadel_base_url()}/management/v1/projects/project-1/roles",
        )


@patch("httpx.request")
def test_grant_role_uses_connect_protocol_and_body_shape(mock_request):
    mock_request.return_value = _fake_response({"id": "grant-1"})

    seed.grant_role("pat", "org-123", "project-1", "user-456", "admin")

    method, url = mock_request.call_args.args
    kwargs = mock_request.call_args.kwargs
    assert method == "POST"
    assert url.endswith(
        "/zitadel.authorization.v2.AuthorizationService/CreateAuthorization"
    )
    assert kwargs["headers"]["Connect-Protocol-Version"] == "1"
    assert kwargs["json"] == {
        "userId": "user-456",
        "projectId": "project-1",
        "organizationId": "org-123",
        "roleKeys": ["admin"],
    }


@patch("httpx.request")
def test_request_raises_and_logs_on_http_error(mock_request, capsys):
    mock_request.return_value = _fake_response({"message": "boom"}, status_code=400)
    mock_request.return_value.raise_for_status.side_effect = Exception("bad request")

    with pytest.raises(Exception, match="bad request"):
        seed._request("pat", "POST", "/v2/organizations", {})

    assert "400" in capsys.readouterr().err


@patch("httpx.request")
def test_the_seed_user_is_also_the_system_admin(mock_request):
    mock_request.return_value = _fake_response({"id": "grant-1"})

    seed.grant_role("pat", "org-123", "project-1", "user-456", "admin", system_admin=True)

    assert mock_request.call_args.kwargs["json"]["roleKeys"] == ["admin", "system_admin"]
    assert seed.PROJECT_ROLES == ["admin", "editor", "viewer", "system_admin"]
