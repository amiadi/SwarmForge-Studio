"""Which addresses Zitadel may call for an organization's sign-in
provider: its own default deny list, minus the internal networks the
installer is told to allow (answers org_sign_in.internal_networks, and the
test Keycloak's own network when test_idp is on)."""

from __future__ import annotations

import ipaddress

import pytest
import yaml

from installer import config, render
from tests.test_installer_render import COMPOSE, IMAGES, SECRETS, STATE, answers
from tests.test_installer_testidp import on, secrets_with_test_idp


def denied(denylist: list[str], address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return any(
        ip.version == ipaddress.ip_network(e).version and ip in ipaddress.ip_network(e)
        for e in denylist
        if "/" in e
    )


def test_by_default_zitadels_own_list():
    assert config.zitadel_denylist(answers()) == list(config.ZITADEL_DENYLIST)


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "169.254.169.254", "10.1.2.3", "172.18.0.17", "192.168.1.159", "::1", "fd00::1"],
)
def test_default_list_closes_private_and_local_addresses(address):
    assert denied(config.zitadel_denylist(answers()), address)


def test_allowed_networks_open_only_themselves():
    a = answers(org_sign_in={"internal_networks": ["10.20.0.15/32", "192.168.7.0/24"]})
    deny = config.zitadel_denylist(a)
    assert "localhost" in deny
    for open_ in ("10.20.0.15", "192.168.7.1", "192.168.7.254"):
        assert not denied(deny, open_), open_
    for closed in (
        "10.20.0.14",
        "10.20.0.16",
        "192.168.6.255",
        "192.168.8.0",
        "172.18.0.17",
        "127.0.0.1",
        "169.254.169.254",
    ):
        assert denied(deny, closed), closed


def test_test_keycloak_network_is_opened_only_when_test_idp_is_on():
    assert denied(config.zitadel_denylist(answers()), "172.31.250.2")
    deny = config.zitadel_denylist(on())
    assert not denied(deny, "172.31.250.2")
    # The stack's own network (Docker picks it inside 172.16.0.0/12) stays closed.
    assert denied(deny, "172.18.0.17") and denied(deny, "172.31.250.16")


@pytest.mark.parametrize(
    ("value", "why"),
    [
        ("10.0.0.0/8", "too wide"),
        ("127.0.0.1/32", "private range"),
        ("169.254.169.254/32", "private range"),
        ("8.8.8.8/32", "private range"),
        ("10.1.2.3/24", "isn't an address"),
        ("keycloak.acme.local", "isn't an address"),
    ],
)
def test_internal_networks_are_checked(value, why):
    errors = config.validate(answers(org_sign_in={"internal_networks": [value]}))
    assert any(e.startswith("org_sign_in.internal_networks:") and why in e for e in errors), errors


def test_internal_networks_must_be_a_list():
    errors = config.validate(answers(org_sign_in={"internal_networks": "10.20.0.15/32"}))
    assert "org_sign_in.internal_networks must be a list of addresses" in errors


def test_test_idp_network_is_checked():
    assert not [e for e in config.validate(on()) if "network" in e]
    errors = config.validate(on(test_idp={"enabled": True, "network": "172.31.250.0/30"}))
    assert any("test_idp.network:" in e and "too small" in e for e in errors), errors


def test_compose_env_and_file(tmp_path):
    env = render.compose_env(
        answers(org_sign_in={"internal_networks": ["10.20.0.15/32"]}),
        SECRETS,
        STATE,
        tmp_path,
        IMAGES,
    )
    deny = env["SWARMFORGE_ZITADEL_DENYLIST"].split(",")
    assert deny[0] == "localhost" and not denied(deny, "10.20.0.15")
    doc = yaml.safe_load((COMPOSE / "docker-compose.prod.yml").read_text())
    assert (
        doc["services"]["zitadel"]["environment"]["ZITADEL_HTTPCLIENT_DENYLIST"]
        == "${SWARMFORGE_ZITADEL_DENYLIST:?}"
    )
    test_env = render.compose_env(on(), secrets_with_test_idp(), STATE, tmp_path, IMAGES)
    assert test_env["SWARMFORGE_TEST_IDP_NETWORK"] == "172.31.250.0/28"
    assert not denied(test_env["SWARMFORGE_ZITADEL_DENYLIST"].split(","), "172.31.250.2")


def test_helm_values():
    a = answers(target="k3s", org_sign_in={"internal_networks": ["10.20.0.15/32"]})
    values = render.helm_values(a, STATE, IMAGES)
    deny = values["zitadel"]["httpClientDenyList"]
    assert not denied(deny, "10.20.0.15") and denied(deny, "10.42.0.5")
    chart = yaml.safe_load((COMPOSE.parent / "helm/swarmforge/values.yaml").read_text())
    assert chart["zitadel"]["httpClientDenyList"] == list(config.ZITADEL_DENYLIST)


def test_dev_stack_opens_private_addresses_but_never_local_ones():
    doc = yaml.safe_load((COMPOSE.parent.parent / "docker-compose.yml").read_text())
    value = doc["services"]["zitadel"]["environment"]["ZITADEL_HTTPCLIENT_DENYLIST"]
    default = value.split(":-", 1)[1].rstrip("}").split(",")
    for closed in ("127.0.0.1", "169.254.169.254", "::1", "fe80::1", "0.0.0.1"):
        assert denied(default, closed), closed
    for open_ in ("192.168.1.159", "10.20.0.15", "172.18.0.17"):
        assert not denied(default, open_), open_
