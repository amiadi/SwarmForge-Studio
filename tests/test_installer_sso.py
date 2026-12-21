"""The installer's single sign-on step (installer/sso.py) and what it
renders for compose and Helm."""

from __future__ import annotations

from installer import config, render, sso
from tests.test_installer_render import (
    IMAGES,
    REPO,
    SECRETS,
    SSO_SECRETS,
    SSO_STATE,
    STATE,
    answers,
)

SEEDED = {**STATE, "seed": {"org_id": "123", "project_id": "p-1", "user_id": "u-1"}}


def test_temporal_gets_a_name_a_certificate_and_a_record():
    a = answers()
    assert config.temporal_host(a) == "temporal.swarmforge.internal"
    assert "temporal.swarmforge.internal" in config.public_hosts(a)
    assert "temporal IN A 192.168.50.10" in render.zone_file(a, serial=1)
    named = answers(system_tools={"temporal_host": "Flows.Example.com."})
    assert config.temporal_host(named) == "flows.example.com"
    assert config.temporal_ui_url(answers(ports={"https": 8443})).endswith(":8443")
    off = answers(system_tools={"temporal_ui": False})
    assert "temporal.swarmforge.internal" not in config.public_hosts(off)
    no_sso = answers(system_tools={"single_sign_on": False, "temporal_ui": False})
    assert not config.temporal_ui_enabled(no_sso)


def test_system_tools_answers_are_checked():
    clash = answers(system_tools={"temporal_host": "grafana.swarmforge.internal"})
    assert any("temporal_host must differ" in e for e in config.validate(clash))
    no_login = answers(system_tools={"single_sign_on": False})
    assert any("needs system_tools.single_sign_on" in e for e in config.validate(no_login))
    no_seed = answers(seed=False)
    assert any("needs the seed" in e for e in config.validate(no_seed))
    ok = answers(seed=False, system_tools={"single_sign_on": False, "temporal_ui": False})
    assert config.validate(ok) == []


def test_first_run_grants_the_seed_admin_and_asks_for_both_tools():
    a = answers()
    assert sso.needs_setup(a, SECRETS, SEEDED)
    args = sso.script_args(a, SECRETS, SEEDED, sync_only=False)
    assert args[:4] == ["--org-id", "123", "--main-project-id", "p-1"]
    assert args[args.index("--grant") + 1] == "u-1"
    assert args[args.index("--grafana-url") + 1] == "https://grafana.swarmforge.internal"
    assert args[args.index("--temporal-url") + 1] == "https://temporal.swarmforge.internal"
    assert args.count("--new-secret") == 2
    # The web interface's sign-in app is set up in the same step.
    assert args[args.index("--web-url") + 1] == "https://api.swarmforge.internal"
    assert "--web-only" not in args


def test_once_set_up_only_the_grants_are_kept_in_step():
    a = answers()
    assert not sso.needs_setup(a, SSO_SECRETS, SSO_STATE)
    args = sso.script_args(a, SSO_SECRETS, SSO_STATE, sync_only=True)
    assert "--sync-only" in args and args[args.index("--system-project-id") + 1] == "p-sys"
    assert "--grant" not in sso.script_args(a, SSO_SECRETS, SSO_STATE, sync_only=False)
    # A new address, or a lost secret, needs the admin step again.
    moved = answers(ports={"https": 8443})
    assert sso.needs_setup(moved, SSO_SECRETS, SSO_STATE)
    lost = {k: v for k, v in SSO_SECRETS.items() if k != "sso_grafana_client_secret"}
    assert sso.needs_setup(a, lost, SSO_STATE)
    assert sso.script_args(a, lost, SSO_STATE, sync_only=False).count("--new-secret") == 1


def test_record_keeps_secrets_apart_and_says_when_to_redeploy():
    secrets, state = dict(SECRETS), dict(SEEDED)
    result = {
        "changed": True,
        "system_project_id": "p-sys",
        "grafana": {"client_id": "g@sf", "client_secret": "s1", "url": "https://g"},
        "system_admins": ["u-1"],
    }
    assert sso.record(result, secrets, state) is True
    assert secrets["sso_grafana_client_secret"] == "s1"
    assert state["sso"]["grafana"] == {"client_id": "g@sf", "url": "https://g"}
    assert "s1" not in str(state)
    # The same answer again (no new secret) needs no redeploy.
    again = {**result, "grafana": {"client_id": "g@sf", "url": "https://g"}}
    assert sso.record(again, secrets, state) is False


def test_parse_result_takes_the_last_json_line():
    assert sso.parse_result('progress\n{"changed": false}\n') == {"changed": False}


def test_a_tool_is_wired_only_once_its_sign_in_is_set_up(tmp_path):
    a = answers()
    plain = render.compose_env(a, SECRETS, SEEDED, tmp_path, IMAGES)
    assert plain["SWARMFORGE_PLATFORM_ORG_ID"] == "123"
    assert not any("SSO" in k or "TEMPORAL_HOST" in k for k in plain)
    names = [p.name for p in render.compose_files(a, REPO, SECRETS, SEEDED)]
    assert "docker-compose.temporal-ui.yml" not in names

    env = render.compose_env(a, SSO_SECRETS, SSO_STATE, tmp_path, IMAGES)
    assert env["SWARMFORGE_AUTH_NETLOC"] == "auth.swarmforge.internal"
    assert env["SWARMFORGE_GRAFANA_SSO_CLIENT_ID"] == "g@sf"
    assert env["SWARMFORGE_TEMPORAL_UI_URL"] == "https://temporal.swarmforge.internal"
    names = [p.name for p in render.compose_files(a, REPO, SSO_SECRETS, SSO_STATE)]
    assert names[-3:] == [
        "docker-compose.sso.yml",
        "docker-compose.sso-grafana.yml",
        "docker-compose.temporal-ui.yml",
    ] or {"docker-compose.sso.yml", "docker-compose.temporal-ui.yml"} <= set(names)
    for path in render.compose_files(a, REPO, SSO_SECRETS, SSO_STATE):
        assert path.exists()


def test_a_non_standard_port_reaches_the_gateways_host_header(tmp_path):
    a = answers(ports={"https": 8443})
    state = {
        **SSO_STATE,
        "sso": {
            "system_project_id": "p-sys",
            "grafana": {"client_id": "g", "url": "https://grafana.swarmforge.internal:8443"},
        },
    }
    env = render.compose_env(a, SSO_SECRETS, state, tmp_path, IMAGES)
    assert env["SWARMFORGE_AUTH_NETLOC"] == "auth.swarmforge.internal:8443"
    assert "SWARMFORGE_TEMPORAL_HOST" not in env


def test_helm_values_wire_a_tool_once_its_sign_in_is_set_up():
    k3s = answers(target="k3s")
    plain = render.helm_values(k3s, SEEDED, IMAGES, secrets=SECRETS)
    assert plain["api"]["platformOrgId"] == "123"
    assert plain["sso"]["enabled"] is False and "temporal" not in plain["hosts"]

    values = render.helm_values(k3s, SSO_STATE, IMAGES, secrets=SSO_SECRETS)
    assert values["sso"] == {
        "enabled": True,
        "grafanaClientId": "g@sf",
        "temporalClientId": "t@sf",
        "temporalUi": True,
    }
    assert values["hosts"]["temporal"] == "temporal.swarmforge.internal"
    # Secrets go to the Kubernetes Secret, never into the values.
    assert "grafana-client-secret" not in str(values)
    secret = render.kubernetes_secret(k3s, SSO_SECRETS, "swarmforge")["stringData"]
    assert secret["sso-grafana-client-secret"] == "grafana-client-secret"
    assert secret["sso-temporal-client-secret"] == "temporal-client-secret"
    assert len(secret["sso-temporal-cookie-secret"]) == 32
    assert (
        "sso-grafana-client-secret"
        not in render.kubernetes_secret(k3s, SECRETS, "ns")["stringData"]
    )


def test_the_web_interface_gets_its_sign_in_even_without_the_tools_sign_in(tmp_path):
    a = answers(system_tools={"single_sign_on": False, "temporal_ui": False})
    assert sso.wanted(a) == {}
    assert sso.needs_setup(a, SECRETS, SEEDED)
    args = sso.script_args(a, SECRETS, SEEDED, sync_only=False)
    assert args[-3:] == ["--web-url", "https://api.swarmforge.internal", "--web-only"]
    assert "--grant" not in args

    state = dict(SEEDED)
    result = {
        "changed": True,
        "web": {"client_id": "w@sf", "url": "https://api.swarmforge.internal"},
    }
    assert sso.record(result, dict(SECRETS), state) is True
    assert sso.web_client_id(a, state) == "w@sf"
    assert not sso.needs_setup(a, SECRETS, state)
    env = render.compose_env(a, SECRETS, state, tmp_path, IMAGES)
    assert env["SWARMFORGE_WEB_CLIENT_ID"] == "w@sf"
    assert not any("SSO" in k for k in env)

    # A new API address needs the app's redirect moved.
    moved = answers(
        system_tools={"single_sign_on": False, "temporal_ui": False}, ports={"https": 8443}
    )
    assert sso.web_client_id(moved, state) == ""
    assert sso.needs_setup(moved, SECRETS, state)


def test_helm_values_carry_the_web_client_id():
    k3s = answers(target="k3s")
    assert render.helm_values(k3s, SEEDED, IMAGES, secrets=SECRETS)["api"]["webClientId"] == ""
    values = render.helm_values(k3s, SSO_STATE, IMAGES, secrets=SSO_SECRETS)
    assert values["api"]["webClientId"] == "w@sf"
