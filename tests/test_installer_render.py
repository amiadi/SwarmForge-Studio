"""The installer's pure parts: answers, rendered files, and that what it
renders matches what the compose files and the Helm chart read."""

from __future__ import annotations

import json
import re
import stat
from pathlib import Path

import pytest

from installer import config, render, testidp
from installer.state import Workdir

REPO = Path(__file__).resolve().parent.parent
COMPOSE = REPO / "deploy" / "compose"
CHART = REPO / "deploy" / "helm" / "swarmforge"


def answers(**overrides) -> dict:
    base = config.load_answers(None)
    base.update(
        {
            "target": "compose",
            "host_ip": "192.168.50.10",
            "dns": {
                "mode": "internal",
                "domain": "swarmforge.internal",
                "api_host": "api.swarmforge.internal",
                "auth_host": "auth.swarmforge.internal",
                "bind_ip": "192.168.50.10",
                "port": 53,
            },
            "tls": {"mode": "internal", "cert_file": None, "key_file": None, "email": None},
            "postgres": {
                "mode": "bundled",
                "host": None,
                "port": 5432,
                "user": "postgres",
                "sslmode": "disable",
            },
        }
    )
    return config.deep_merge(base, overrides)


SECRETS = {
    "db_password": "p@ss/word:1",
    "zitadel_masterkey": "m" * 32,
    "zitadel_admin_password": "Admin-pass-1!aA",
    "login_cookie_secret": "c" * 48,
    "swarmforge_secrets_keys": "a2V5" * 11,
    "grafana_admin_password": "grafana-pass-1",
}
STATE = {"seed_pat_expires": "2030-01-01T00:00:00Z", "seed": {"org_id": "123"}}
IMAGES = {"api": "swarmforge/api:abc", "worker": "swarmforge/worker:abc"}
# After the single sign-on step set up both tools (installer/sso.py).
SSO_SECRETS = {
    **SECRETS,
    "sso_grafana_client_secret": "grafana-client-secret",
    "sso_temporal_client_secret": "temporal-client-secret",
    "sso_temporal_cookie_secret": "k" * 32,
}
SSO_STATE = {
    **STATE,
    "seed": {"org_id": "123", "project_id": "p-1", "user_id": "u-1"},
    "sso": {
        "system_project_id": "p-sys",
        "grafana": {"client_id": "g@sf", "url": "https://grafana.swarmforge.internal"},
        "temporal": {"client_id": "t@sf", "url": "https://temporal.swarmforge.internal"},
        "web": {"client_id": "w@sf", "url": "https://api.swarmforge.internal"},
    },
}


# -- answers -------------------------------------------------------------
def test_defaults_alone_are_not_enough():
    errors = config.validate(config.load_answers(None))
    assert any("target" in e for e in errors)
    assert any("host_ip" in e for e in errors)


def test_complete_internal_answers_validate():
    assert config.validate(answers()) == []


def test_letsencrypt_needs_a_public_domain_and_standard_ports():
    a = answers(tls={"mode": "letsencrypt", "email": "ops@example.com"}, ports={"http": 8080})
    errors = config.validate(a)
    assert any("public domain" in e for e in errors)
    assert any("80 and 443" in e for e in errors)


def test_external_postgres_needs_a_host():
    errors = config.validate(answers(postgres={"mode": "external", "sslmode": "require"}))
    assert any("postgres.host" in e for e in errors)


def test_same_host_for_api_and_auth_is_rejected():
    a = answers()
    a["dns"]["auth_host"] = a["dns"]["api_host"]
    assert any("different" in e for e in config.validate(a))


def test_unknown_keys_in_answers_file_are_rejected(tmp_path):
    path = tmp_path / "a.json"
    path.write_text(json.dumps({"target": "compose", "tsl": {}}))
    with pytest.raises(ValueError, match="unknown keys"):
        config.load_answers(path)


def test_example_answers_file_loads():
    example = REPO / "docs" / "deployment" / "answers.example.json"
    loaded = config.load_answers(example)
    assert loaded["target"] in config.TARGETS


def test_urls_include_a_non_standard_port():
    a = answers(ports={"http": 8080, "https": 8443})
    assert config.auth_url(a) == "https://auth.swarmforge.internal:8443"
    assert config.api_url(answers()) == "https://api.swarmforge.internal"


# -- compose ---------------------------------------------------------------
def referenced_variables() -> set[str]:
    """${NAME...} in the compose files and {$NAME} in the Caddyfile,
    without a default value."""
    names: set[str] = set()
    for path in COMPOSE.glob("docker-compose*.yml"):
        for match in re.finditer(r"\$\{([A-Z0-9_]+)([^}]*)\}", path.read_text()):
            if not match.group(2).startswith(":-"):
                names.add(match.group(1))
    for caddyfile in ("Caddyfile", "Caddyfile.grafana", "Caddyfile.temporal", "Caddyfile.test-idp"):
        names |= set(re.findall(r"\{\$([A-Z0-9_]+)\}", (COMPOSE / caddyfile).read_text()))
    return names


def test_compose_env_provides_every_variable_the_files_need(tmp_path):
    secrets = dict(SSO_SECRETS)
    testidp.ensure_secrets(secrets)
    a = answers(test_idp={"enabled": True})
    env = render.compose_env(a, secrets, SSO_STATE, tmp_path, IMAGES)
    missing = referenced_variables() - set(env)
    assert not missing, f"compose files read variables the installer doesn't set: {missing}"


def test_database_url_escapes_the_password(tmp_path):
    env = render.compose_env(answers(), SECRETS, STATE, tmp_path, IMAGES)
    assert env["SWARMFORGE_DB_PASSWORD_URLENC"] == "p%40ss%2Fword%3A1"
    url = render.database_url(answers(), SECRETS)
    assert url == "postgresql+asyncpg://postgres:p%40ss%2Fword%3A1@postgres:5432/swarmforge"


def test_external_postgres_with_tls():
    a = answers(
        postgres={
            "mode": "external",
            "host": "db.example.com",
            "port": 6432,
            "user": "sf",
            "sslmode": "require",
        }
    )
    assert render.database_url(a, SECRETS).endswith("@db.example.com:6432/swarmforge?ssl=require")
    assert render.zitadel_dsn(a, SECRETS).endswith("/zitadel?sslmode=require")


def test_env_file_quotes_values_and_refuses_quotes():
    text = render.env_file_text({"B": "x$y", "A": "1"})
    assert text.splitlines()[1:] == ["A='1'", "B='x$y'"]
    with pytest.raises(ValueError):
        render.env_file_text({"A": "it's"})


def test_compose_files_follow_the_answers():
    names = [p.name for p in render.compose_files(answers(), REPO)]
    assert names == [
        "docker-compose.prod.yml",
        "docker-compose.postgres.yml",
        "docker-compose.observability.yml",
        "docker-compose.dns.yml",
    ]
    swarm = answers(
        target="swarm",
        postgres={"mode": "external"},
        dns={"mode": "existing"},
        observability={"enabled": False},
    )
    assert [p.name for p in render.compose_files(swarm, REPO)] == ["docker-compose.prod.yml"]
    for path in render.compose_files(answers(), REPO):
        assert path.exists()


def test_caddy_tls_setting():
    assert render.caddy_tls(answers()) == "/certs/tls.crt /certs/tls.key"
    le = answers(tls={"mode": "letsencrypt", "email": "ops@example.com"})
    assert render.caddy_tls(le) == "ops@example.com"


# -- DNS -------------------------------------------------------------------
def test_zone_file_answers_for_every_host():
    zone = render.zone_file(answers(), serial=2026010101)
    assert "$ORIGIN swarmforge.internal." in zone
    assert "api IN A 192.168.50.10" in zone
    assert "auth IN A 192.168.50.10" in zone
    assert "2026010101" in zone


def test_a_changed_zone_gets_a_larger_serial():
    """CoreDNS reloads a zone only when its serial goes up: a re-run the
    same day that adds a name (keycloak.<domain>) must raise it."""
    first = render.next_zone_file(answers(), None, today="20261218")
    assert render.zone_serial(first) == 2026121801
    # Nothing changed: the same file, the same serial.
    assert render.next_zone_file(answers(), first, today="20261218") == first
    with_idp = answers(test_idp={"enabled": True})
    second = render.next_zone_file(with_idp, first, today="20261218")
    assert "keycloak IN A 192.168.50.10" in second
    assert render.zone_serial(second) == 2026121802
    # Another change the same day, then one on a later day.
    third = render.next_zone_file(answers(), second, today="20261218")
    assert render.zone_serial(third) == 2026121803
    fourth = render.next_zone_file(with_idp, third, today="20261219")
    assert render.zone_serial(fourth) == 2026121901
    # A serial already past today's (many changes in a day) still goes up.
    late = render.zone_file(answers(), serial=2026121999)
    later = render.next_zone_file(with_idp, late, today="20261219")
    assert render.zone_serial(later) == 2026122000
    # A file this installer didn't write (no serial) starts at today's.
    fresh = render.next_zone_file(answers(), "junk", today="20261218")
    assert render.zone_serial(fresh) == 2026121801


def test_corefile_never_forwards():
    core = render.corefile(answers())
    assert core.startswith("#")
    assert "swarmforge.internal:53" in core
    assert "forward" not in core.replace("never\n# forwards", "")


# -- Kubernetes --------------------------------------------------------------
def test_kubernetes_secret_has_every_key_the_chart_reads():
    used: set[str] = set()
    for path in (CHART / "templates").glob("*.yaml"):
        if path.name in ("email.yaml", "members.yaml", "admin-api.yaml"):
            # The chart's own email, member-management and admin API setup
            # Jobs (email.configure, members.configure, adminApi.configure:
            # off unless Helm is used without the installer) read keys the
            # operator adds; the installer sets them up itself.
            continue
        used |= set(
            re.findall(r"secretKeyRef:\s*\n\s*name:[^\n]*\n\s*key:\s*([\w-]+)", path.read_text())
        )
    # With the system tools' sign-in set up (the chart's `sso`), the test
    # identity providers on (the chart's `testIdp`) and a mail server
    # (smtp-password, which Grafana reads when it has mail).
    secrets = {**SSO_SECRETS, "smtp_password": "x"}
    testidp.ensure_secrets(secrets)
    a = answers(target="k3s", test_idp={"enabled": True})
    secret = render.kubernetes_secret(a, secrets, "swarmforge")
    assert used, "no secretKeyRef found in the chart"
    assert used <= set(secret["stringData"])
    # The Samba passwords the chart reads by login (a range over
    # testIdp.samba.logins) are there too.
    for login, *_ in testidp.SAMBA_USERS:
        assert f"test-idp-password-{login}" in secret["stringData"]


def test_the_chart_defaults_to_a_cluster_ip_dns_service():
    text = (CHART / "values.yaml").read_text()
    section = text[text.index("\ndns:") : text.index("\napi:")]
    assert re.search(r"^    type: ClusterIP$", section, re.M)


def test_helm_values_match_the_chart_defaults_shape():
    import_values = render.helm_values(answers(target="k3s"), STATE, IMAGES)
    defaults_text = (CHART / "values.yaml").read_text()
    for top in import_values:
        assert re.search(rf"^{top}:", defaults_text, re.M), f"{top} isn't a key in values.yaml"
    assert import_values["dns"]["enabled"] is True
    assert import_values["dns"]["targetIP"] == "192.168.50.10"
    # Only on the cluster's own address: a LoadBalancer on k3s takes the
    # node's port 53 and with it the host's own DNS lookups.
    assert import_values["dns"]["service"] == {"type": "ClusterIP", "port": 53}
    # Not for computers on the network unless asked.
    assert import_values["dns"]["lan"]["enabled"] is False
    assert import_values["api"]["unlimitedOrgId"] == "123"


def test_dns_for_the_network_on_kubernetes_is_never_port_53():
    a = answers(target="k3s")
    a["dns"].update({"lan": True, "port": None})
    assert config.dns_port(a) == config.K8S_DNS_LAN_PORT != 53
    assert config.validate(a) == []
    values = render.helm_values(a, STATE, IMAGES)
    assert values["dns"]["lan"] == {"enabled": True, "port": config.K8S_DNS_LAN_PORT}
    assert values["dns"]["service"] == {"type": "ClusterIP", "port": 53}
    a["dns"]["port"] = 53
    assert any("dns.port can't be 53" in e for e in config.validate(a))
    # Cluster IP only: port 53 there is the cluster's own address, fine.
    a["dns"]["lan"] = False
    assert config.validate(a) == []
    assert render.helm_values(a, STATE, IMAGES)["dns"]["lan"]["enabled"] is False


def test_dns_on_docker_still_defaults_to_port_53(tmp_path):
    a = answers()
    a["dns"]["port"] = None
    assert config.dns_port(a) == 53
    assert config.dns_on_lan(a) is True
    env = render.compose_env(a, SECRETS, STATE, tmp_path, IMAGES)
    assert env["SWARMFORGE_DNS_PORT"] == "53"


def test_the_chart_refuses_a_network_dns_port_of_53():
    text = (CHART / "templates" / "dns.yaml").read_text()
    assert "dns.lan.port can't be 53" in text


# -- state -------------------------------------------------------------------
def test_secrets_are_generated_once_and_kept_private(tmp_path):
    wd = Workdir(tmp_path / "wd")
    wd.ensure()
    first = wd.ensure_secrets()
    second = wd.ensure_secrets()
    assert first == second
    assert stat.S_IMODE(wd.secrets_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(wd.path.stat().st_mode) == 0o700
    import base64

    assert len(base64.urlsafe_b64decode(first["swarmforge_secrets_keys"])) == 32
    assert re.search(r"[A-Z]", first["zitadel_admin_password"])
    assert re.search(r"[^A-Za-z0-9]", first["zitadel_admin_password"])


def test_provided_secret_wins(tmp_path):
    wd = Workdir(tmp_path)
    wd.ensure()
    assert wd.ensure_secrets({"db_password": "given"})["db_password"] == "given"


def test_first_install_state_is_fixed(tmp_path):
    wd = Workdir(tmp_path)
    state = wd.first_install_state({})
    again = wd.first_install_state(dict(state))
    assert state == again
    assert state["seed_pat_expires"] > state["created_at"]


def test_image_tag_follows_the_source(tmp_path):
    from installer.targets.base import source_hash

    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "x.py").write_text("a = 1\n")
    (tmp_path / "Dockerfile").write_text("FROM x\n")
    first = source_hash(tmp_path)
    (tmp_path / "app" / "__pycache__").mkdir()
    (tmp_path / "app" / "__pycache__" / "x.pyc").write_bytes(b"\0")
    assert source_hash(tmp_path) == first  # caches don't count
    (tmp_path / "app" / "x.py").write_text("a = 2\n")
    assert source_hash(tmp_path) != first
    assert source_hash(REPO) == source_hash(REPO)


def test_image_tag_follows_the_web_interface(tmp_path):
    # The image also carries the built web interface, so a change under
    # web/ alone must give a new tag; build output and installs don't count.
    from installer.targets.base import source_hash

    (tmp_path / "Dockerfile").write_text("FROM x\n")
    (tmp_path / "web" / "src").mkdir(parents=True)
    (tmp_path / "web" / "src" / "App.tsx").write_text("export const a = 1;\n")
    first = source_hash(tmp_path)
    for junk in ("node_modules/x/index.js", "dist/index.html"):
        path = tmp_path / "web" / junk
        path.parent.mkdir(parents=True)
        path.write_text("x\n")
    assert source_hash(tmp_path) == first
    (tmp_path / "web" / "src" / "App.tsx").write_text("export const a = 2;\n")
    assert source_hash(tmp_path) != first


def test_failing_containers_picks_the_ones_to_read_logs_from():
    import json

    from installer.targets.kubernetes import failing_containers

    pods = {
        "items": [
            {
                "metadata": {"name": "api-1"},
                "status": {
                    "initContainerStatuses": [
                        {"name": "migrate", "ready": True, "state": {"terminated": {"exitCode": 0}}}
                    ],
                    "containerStatuses": [
                        {
                            "name": "api",
                            "ready": False,
                            "restartCount": 4,
                            "state": {"waiting": {"reason": "CrashLoopBackOff"}},
                        }
                    ],
                },
            },
            {
                "metadata": {"name": "zitadel-1"},
                "status": {
                    "containerStatuses": [
                        {"name": "zitadel", "ready": True, "state": {"running": {}}},
                        {
                            "name": "login",
                            "ready": False,
                            "restartCount": 0,
                            "state": {"running": {}},
                        },
                    ]
                },
            },
            {
                "metadata": {"name": "worker-1"},
                "status": {
                    "containerStatuses": [
                        {
                            "name": "worker",
                            "ready": False,
                            "state": {"waiting": {"reason": "PodInitializing"}},
                        }
                    ]
                },
            },
        ]
    }
    assert failing_containers(json.dumps(pods)) == [
        ("api-1", "api", True),
        ("zitadel-1", "login", False),
    ]
    assert failing_containers("") == []
    assert failing_containers("not json") == []


# -- observability -------------------------------------------------------------
OBS = CHART / "files" / "observability"


def test_grafana_host_defaults_to_the_domain():
    assert config.grafana_host(answers()) == "grafana.swarmforge.internal"
    existing = answers(dns={"mode": "existing", "domain": None, "api_host": "api.corp.example.com"})
    assert config.grafana_host(existing) == "grafana.corp.example.com"
    named = answers(observability={"grafana_host": "Metrics.Example.com."})
    assert config.grafana_host(named) == "metrics.example.com"
    assert config.grafana_url(answers(ports={"https": 8443})).endswith(":8443")


def test_observability_answers_are_checked():
    assert config.validate(answers()) == []
    clash = answers(observability={"grafana_host": "api.swarmforge.internal"})
    assert any("grafana_host must differ" in e for e in config.validate(clash))
    bad_days = answers(observability={"retention_days": 0})
    assert any("retention_days" in e for e in config.validate(bad_days))
    off = answers(observability={"enabled": False, "grafana_host": "not a host"})
    assert config.validate(off) == []


def test_grafana_gets_a_name_a_certificate_and_a_record():
    a = answers()
    assert "grafana.swarmforge.internal" in config.public_hosts(a)
    assert "grafana IN A 192.168.50.10" in render.zone_file(a, serial=1)
    off = answers(observability={"enabled": False}, system_tools={"temporal_ui": False})
    assert config.public_hosts(off) == ["api.swarmforge.internal", "auth.swarmforge.internal"]
    assert "grafana" not in render.zone_file(off, serial=1)


def test_compose_env_for_observability(tmp_path):
    env = render.compose_env(
        answers(observability={"retention_days": 30}), SECRETS, STATE, tmp_path, IMAGES
    )
    assert env["SWARMFORGE_GRAFANA_HOST"] == "grafana.swarmforge.internal"
    assert env["SWARMFORGE_GRAFANA_URL"] == "https://grafana.swarmforge.internal"
    assert env["SWARMFORGE_OBS_RETENTION"] == "720h"
    off = render.compose_env(
        answers(observability={"enabled": False}), SECRETS, STATE, tmp_path, IMAGES
    )
    assert not any(k.startswith(("SWARMFORGE_GRAFANA", "SWARMFORGE_OBS")) for k in off)


def test_prometheus_finds_the_worker_on_each_target():
    template = (OBS / "prometheus.yml").read_text()
    compose = render.prometheus_config(template, "compose")
    swarm = render.prometheus_config(template, "swarm")
    assert '"worker"' in compose and '"temporal"' in compose
    assert '"tasks.worker"' in swarm and '"tasks.temporal"' in swarm
    assert '_DNS__"' not in compose and '_DNS__"' not in swarm


def test_helm_values_for_observability():
    values = render.helm_values(answers(target="k3s"), STATE, IMAGES)
    assert values["observability"]["enabled"] is True
    assert values["observability"]["retention"] == "336h"
    # No mail server in these answers: Grafana gets none either.
    assert values["observability"]["grafana"]["mail"]["enabled"] is False
    assert values["hosts"]["grafana"] == "grafana.swarmforge.internal"
    off = render.helm_values(answers(target="k3s", observability={"enabled": False}), STATE, IMAGES)
    assert off["observability"] == {"enabled": False}
    assert "grafana" not in off["hosts"]


def test_health_check_includes_grafana():
    from installer import health

    hosts = {p.host for p in health.probes(answers())}
    assert "grafana.swarmforge.internal" in hosts
    off = {p.host for p in health.probes(answers(observability={"enabled": False}))}
    assert "grafana.swarmforge.internal" not in off


def test_dashboards_are_up_to_date():
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "grafana_dashboards.py"), "--check"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_dashboards_and_alerts_use_the_provisioned_data_sources():
    yaml = pytest.importorskip("yaml")
    known = {"prometheus", "loki", "tempo", "__expr__"}
    for path in (OBS / "dashboards").glob("*.json"):
        board = json.loads(path.read_text())
        for panel in board["panels"]:
            for target in panel.get("targets", []):
                assert target["datasource"]["uid"] in known, (path.name, panel["title"])
    rules = yaml.safe_load((OBS / "grafana-alerts.yml").read_text())["groups"][0]["rules"]
    uids = [rule["uid"] for rule in rules]
    assert len(uids) == len(set(uids))
    for rule in rules:
        assert {d["datasourceUid"] for d in rule["data"]} <= known
    datasources = yaml.safe_load((OBS / "grafana-datasources.yml").read_text())["datasources"]
    assert {d["uid"] for d in datasources} == {"prometheus", "loki", "tempo"}


def test_compose_target_writes_the_observability_files(tmp_path):
    from installer.targets.base import Context
    from installer.targets.docker import ComposeTarget

    secrets = dict(SECRETS)
    ctx = Context(
        ui=None,
        runner=None,
        workdir=Workdir(tmp_path),
        answers=answers(),
        secrets=secrets,
        state=STATE,
        host=None,
        repo=REPO,
        images=IMAGES,
    )
    ComposeTarget(ctx).write_files()
    out = tmp_path / "observability"
    assert '"worker"' in (out / "prometheus.yml").read_text()
    assert (out / "grafana" / "provisioning" / "alerting" / "swarmforge.yml").exists()
    assert len(list((out / "grafana" / "dashboards").glob("*.json"))) == 3
    caddy = (tmp_path / "compose" / "Caddyfile").read_text()
    assert "{$SWARMFORGE_GRAFANA_HOST}" in caddy
    for name in ("temporal-schema.sh", "temporal-namespace.sh", "db-init.sh"):
        assert (tmp_path / "compose" / name).exists()
    env = (tmp_path / "swarmforge.env").read_text()
    assert "grafana-pass-1" in env
    assert stat.S_IMODE((tmp_path / "swarmforge.env").stat().st_mode) == 0o600


class _Runner:
    dry_run = False

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def run(self, args, **kwargs):
        import subprocess

        self.calls.append(list(args))
        return subprocess.CompletedProcess(list(args), 0, "", "")


class _UI:
    def info(self, text: str) -> None:
        pass

    def warn(self, text: str) -> None:
        raise AssertionError(text)


def _compose_target(tmp_path, a):
    from installer.targets.base import Context
    from installer.targets.docker import ComposeTarget

    secrets = dict(SECRETS)
    testidp.ensure_secrets(secrets)
    ctx = Context(
        ui=_UI(),
        runner=_Runner(),
        workdir=Workdir(tmp_path),
        answers=a,
        secrets=secrets,
        state=STATE,
        host=None,
        repo=REPO,
        images=IMAGES,
    )
    return ComposeTarget(ctx)


def _dns_restarts(target) -> int:
    return sum(1 for call in target.run.calls if call[-2:] == ["restart", "dns"])


def test_a_rerun_that_adds_a_name_restarts_the_dns_server(tmp_path):
    """The DNS server reads its files from a mounted directory, so a re-run
    that changes them restarts it after `up` (once), and one that changes
    nothing doesn't."""
    first = _compose_target(tmp_path, answers())
    first.write_files()
    assert first.dns_changed is False  # a first install starts it fresh
    first.restart_dns()
    assert _dns_restarts(first) == 0

    again = _compose_target(tmp_path, answers())
    again.write_files()
    assert again.dns_changed is False
    zone = (tmp_path / "dns" / "zone.db").read_text()

    rerun = _compose_target(tmp_path, answers(test_idp={"enabled": True}))
    rerun.write_files()
    new_zone = (tmp_path / "dns" / "zone.db").read_text()
    assert "keycloak IN A" in new_zone
    assert render.zone_serial(new_zone) > render.zone_serial(zone)
    rerun.restart_dns()
    rerun.restart_dns()
    assert _dns_restarts(rerun) == 1


def test_the_api_knows_its_own_address_for_connecting_services(tmp_path):
    # Without it the API thought it was http://localhost:8000, so "My
    # accounts" refused to come back to the real address and Slack would
    # have been sent back to localhost.
    env = render.compose_env(answers(), SECRETS, STATE, tmp_path, IMAGES)
    assert env["SWARMFORGE_PUBLIC_BASE_URL"] == "https://api.swarmforge.internal"
    on_8443 = answers(ports={"http": 8080, "https": 8443})
    env = render.compose_env(on_8443, SECRETS, STATE, tmp_path, IMAGES)
    assert env["SWARMFORGE_PUBLIC_BASE_URL"] == "https://api.swarmforge.internal:8443"


def test_the_chart_gives_the_api_its_own_address():
    chart = Path(__file__).parent.parent / "deploy/helm/swarmforge"
    template = (chart / "templates/app.yaml").read_text()
    assert "SWARMFORGE_PUBLIC_BASE_URL" in template
    assert '"host" .Values.hosts.api' in template
