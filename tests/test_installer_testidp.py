"""The test identity providers (installer/testidp.py): off by default,
compose only, nothing on the host, and what the installer hands Samba,
Keycloak, the proxy and Zitadel."""

from __future__ import annotations

import json
import stat

import yaml

from installer import cli, config, render, testidp
from tests.test_installer_email import QuietUI
from tests.test_installer_members import make_compose_target
from tests.test_installer_render import COMPOSE, IMAGES, REPO, SECRETS, STATE, answers


def on(**overrides) -> dict:
    overrides.setdefault("test_idp", {"enabled": True})
    return answers(**overrides)


def test_off_by_default():
    a = answers()
    assert config.test_idp_enabled(a) is False
    assert "keycloak.swarmforge.internal" not in config.public_hosts(a)
    files = render.compose_files(a, REPO)
    assert COMPOSE / "docker-compose.test-idp.yml" not in files


def test_on_adds_the_compose_file_and_the_keycloak_name():
    a = on()
    assert config.validate(a) == []
    assert COMPOSE / "docker-compose.test-idp.yml" in render.compose_files(a, REPO)
    assert config.keycloak_host(a) == "keycloak.swarmforge.internal"
    assert "keycloak.swarmforge.internal" in config.public_hosts(a)
    # The internal DNS zone gets a record for it, like the other names.
    assert "keycloak IN A 192.168.50.10" in render.zone_file(a)


def test_keycloak_host_can_be_set_and_must_be_distinct():
    a = on(test_idp={"enabled": True, "keycloak_host": "IdP.Example.com."})
    assert config.keycloak_host(a) == "idp.example.com"
    clash = on(test_idp={"enabled": True, "keycloak_host": "api.swarmforge.internal"})
    assert any("keycloak_host must differ" in e for e in config.validate(clash))
    bad = on(test_idp={"enabled": True, "keycloak_host": "not a host"})
    assert any("keycloak_host must be a host name" in e for e in config.validate(bad))


def test_compose_target_only():
    errors = config.validate(on(target="k3s"))
    assert any("only on the compose target" in e for e in errors)


def test_secrets_are_generated_once_and_meet_complexity_rules():
    secrets: dict[str, str] = {}
    assert testidp.ensure_secrets(secrets) is True
    assert set(testidp.secret_names()) <= set(secrets)
    first = dict(secrets)
    assert testidp.ensure_secrets(secrets) is False
    assert secrets == first
    for value in secrets.values():
        assert any(c.isupper() for c in value) and any(c.islower() for c in value)
        assert any(c.isdigit() for c in value) and "-" in value
        assert "'" not in value and len(value) >= 20


def secrets_with_test_idp() -> dict:
    secrets = dict(SECRETS)
    testidp.ensure_secrets(secrets)
    return secrets


def test_compose_env(tmp_path):
    secrets = secrets_with_test_idp()
    env = render.compose_env(on(), secrets, STATE, tmp_path, IMAGES)
    assert env["SWARMFORGE_KEYCLOAK_HOST"] == "keycloak.swarmforge.internal"
    assert env["SWARMFORGE_KEYCLOAK_URL"] == "https://keycloak.swarmforge.internal"
    assert env["SWARMFORGE_KEYCLOAK_SITE"] == "keycloak.swarmforge.internal"
    assert env["SWARMFORGE_TEST_IDP_SAMBA_REALM"] == "AD.SWARMFORGE.INTERNAL"
    assert env["SWARMFORGE_TEST_IDP_SAMBA_USERS"].split() == [
        "alice:Alice:Admin:swarmforge-admins",
        "bob:Bob:User:swarmforge-users",
        "carol:Carol:Leaver:swarmforge-users",
        "ldapbind:LDAP:Bind:swarmforge-service",
    ]
    assert env["SWARMFORGE_TEST_IDP_PASSWORD_BOB"] == secrets["test_idp_password_bob"]
    assert "SWARMFORGE_KEYCLOAK_HOST" not in render.compose_env(
        answers(), SECRETS, STATE, tmp_path, IMAGES
    )


def test_non_standard_port_lists_both_site_addresses(tmp_path):
    a = on(ports={"http": 8080, "https": 8443})
    env = render.compose_env(a, secrets_with_test_idp(), STATE, tmp_path, IMAGES)
    assert env["SWARMFORGE_KEYCLOAK_URL"] == "https://keycloak.swarmforge.internal:8443"
    assert env["SWARMFORGE_KEYCLOAK_SITE"] == (
        "keycloak.swarmforge.internal, keycloak.swarmforge.internal:8443"
    )


def test_realm_has_the_users_and_a_client_that_only_returns_to_the_sign_in_service():
    secrets = secrets_with_test_idp()
    realm = testidp.keycloak_realm(on(), secrets)
    assert realm["realm"] == "acme" and realm["registrationAllowed"] is False
    users = {u["username"]: u for u in realm["users"]}
    assert set(users) == {"dana", "erin"}
    assert users["dana"]["email"] == "dana@acme.swarmforge.internal"
    assert users["dana"]["credentials"][0]["value"] == secrets["test_idp_password_dana"]
    (client,) = realm["clients"]
    assert client["clientId"] == "zitadel" and client["publicClient"] is False
    assert client["secret"] == secrets["test_idp_keycloak_client_secret"]
    assert client["redirectUris"] == ["https://auth.swarmforge.internal/*"]
    assert client["directAccessGrantsEnabled"] is False


def test_compose_file_publishes_no_host_ports_and_adds_no_privileges():
    doc = yaml.safe_load((COMPOSE / "docker-compose.test-idp.yml").read_text())
    for name in ("samba", "keycloak"):
        service = doc["services"][name]
        assert "ports" not in service, name
        assert not service.get("privileged"), name
        assert not service.get("cap_add"), name
        assert "no-new-privileges:true" in service["security_opt"]
    assert doc["services"]["keycloak"]["cap_drop"] == ["ALL"]
    proxy = doc["services"]["proxy"]
    # Keycloak's name points at the proxy only on the small idp-test
    # network, the one private network Zitadel may call.
    assert proxy["networks"]["idp-test"]["aliases"] == ["${SWARMFORGE_KEYCLOAK_HOST:?}"]
    assert "internal" not in proxy["networks"]
    assert doc["networks"]["idp-test"]["ipam"]["config"] == [
        {"subnet": "${SWARMFORGE_TEST_IDP_NETWORK:?}"}
    ]
    zitadel = doc["services"]["zitadel"]
    assert zitadel["networks"] == ["idp-test"]
    assert zitadel["environment"]["SSL_CERT_DIR"] == "/swarmforge-ca"
    assert zitadel["volumes"][0]["read_only"] is True


def test_compose_target_writes_the_realm_and_the_ca(tmp_path):
    tmp_path.chmod(0o700)
    secrets = secrets_with_test_idp()
    target = make_compose_target(tmp_path, secrets)
    target.ctx.answers = target.answers = on()
    certs = tmp_path / "certs"
    certs.mkdir()
    (certs / "ca.crt").write_text("-----BEGIN CERTIFICATE-----\nCA\n")
    target.write_files()
    realm = tmp_path / "test-idp" / "keycloak" / "realm-acme.json"
    assert json.loads(realm.read_text())["realm"] == "acme"
    assert stat.S_IMODE(realm.stat().st_mode) == 0o644
    ca = tmp_path / "test-idp" / "ca" / "ca.crt"
    assert ca.read_text().endswith("CA\n")
    assert stat.S_IMODE(tmp_path.stat().st_mode) == 0o700
    caddyfile = (tmp_path / "compose" / "Caddyfile").read_text()
    assert "{$SWARMFORGE_KEYCLOAK_SITE}" in caddyfile
    assert "reverse_proxy keycloak:8080" in caddyfile
    # The containers get the test users' passwords from the env file (0600).
    env = (tmp_path / "swarmforge.env").read_text()
    assert secrets["test_idp_password_alice"] in env


def test_summary_names_users_but_never_passwords():
    secrets = secrets_with_test_idp()
    lines = "\n".join(testidp.summary_lines(on()))
    assert "not for production" in lines and "alice" in lines and "dana" in lines
    for value in secrets.values():
        assert value not in lines
    ui = QuietUI()
    cli.plan_summary(ui, on())
    assert any("Test IdPs" in line for line in ui.lines)
