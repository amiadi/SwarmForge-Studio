"""k3s and any Kubernetes cluster: the Helm chart in deploy/helm/swarmforge,
one Secret applied with kubectl (never in Helm values or on a command
line), and `helm upgrade --install --wait`. If the release doesn't come
up, the installer first saves the failing pods' logs, then rolls back
itself (helm's own --atomic would delete the pods before their logs are
read)."""

from __future__ import annotations

import base64
import hashlib
import json
import platform
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

from installer import adminapi, config, render, testidp
from installer.mailserver import EMAIL_SHELL
from installer.members import MEMBERS_SHELL
from installer.runner import CommandError
from installer.sso import SSO_SHELL
from installer.state import write_private
from installer.targets.base import SEED_SHELL, DeployError, Target, parse_seed_output, seed_args

RELEASE = "swarmforge"
HELM_VERSION = "v3.19.0"
CERT_MANAGER_VERSION = "v1.21.3"


def helm_arch() -> str:
    machine = platform.machine().lower()
    return {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(
        machine, machine
    )


def tls_secret(namespace: str, crt: Path, key: Path) -> dict:
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": "swarmforge-tls",
            "namespace": namespace,
            "labels": {"app.kubernetes.io/part-of": "swarmforge"},
        },
        "type": "kubernetes.io/tls",
        "data": {
            "tls.crt": base64.b64encode(crt.read_bytes()).decode("ascii"),
            "tls.key": base64.b64encode(key.read_bytes()).decode("ascii"),
        },
    }


def failing_containers(pods_json: str) -> list[tuple[str, str, bool]]:
    """(pod, container, has restarted) for every container that isn't ready,
    init containers that haven't finished included, so their logs can be
    saved before the rollback removes them."""
    try:
        items = json.loads(pods_json).get("items", []) if pods_json else []
    except ValueError:
        return []
    found = []
    for pod in items:
        name = pod.get("metadata", {}).get("name", "")
        status = pod.get("status", {})
        for key in ("initContainerStatuses", "containerStatuses"):
            for cs in status.get(key) or []:
                state = cs.get("state", {})
                restarted = bool(cs.get("restartCount"))
                if cs.get("ready"):
                    continue
                if state.get("terminated", {}).get("exitCode") == 0:
                    continue  # an init container that finished
                if state.get("waiting", {}).get("reason") == "PodInitializing":
                    continue  # never started: nothing to read
                found.append((name, cs.get("name", ""), restarted))
    return found


class KubernetesTarget(Target):
    name = "kubernetes"

    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        self.namespace = self.answers["kubernetes"].get("namespace") or "swarmforge"
        self.env: dict[str, str] = {}
        if self.answers["target"] == "k3s" and ctx.host.k3s_kubeconfig:
            self.env["KUBECONFIG"] = ctx.host.k3s_kubeconfig
        self.helm_bin = self.run.which("helm") or str(ctx.workdir.path / "bin" / "helm")

    # -- commands ------------------------------------------------------
    def kubectl_base(self) -> list[str]:
        base = ["kubectl"] if self.run.which("kubectl") else ["k3s", "kubectl"]
        context = self.answers["kubernetes"].get("context")
        if context:
            base += ["--context", context]
        return base

    def kubectl(self, *args: str, **kwargs):
        return self.run.run([*self.kubectl_base(), *args], env=self.env, **kwargs)

    def kubectl_out(self, *args: str) -> str:
        return self.run.output([*self.kubectl_base(), *args], env=self.env)

    def apply(self, manifest: dict) -> None:
        """Through stdin, so secret values never appear on a command line."""
        self.kubectl("apply", "-f", "-", input_text=json.dumps(manifest), log_output=False)

    def helm(self, *args: str, **kwargs):
        base = [self.helm_bin]
        context = self.answers["kubernetes"].get("context")
        if context:
            base += ["--kube-context", context]
        return self.run.run([*base, *args], env=self.env, **kwargs)

    # -- helm ------------------------------------------------------------
    def ensure_helm(self) -> None:
        if Path(self.helm_bin).exists() or self.run.dry_run:
            return
        if not self.ui.confirm(
            f"Helm isn't installed. Download Helm {HELM_VERSION} from get.helm.sh into "
            f"{self.ctx.workdir.path / 'bin'} (nothing is installed system-wide)?",
            True,
            assume=bool(self.answers.get("allow_host_changes")),
        ):
            raise DeployError(
                "Helm is needed for this target; install it and run the installer again"
            )
        name = f"helm-{HELM_VERSION}-linux-{helm_arch()}.tar.gz"
        url = f"https://get.helm.sh/{name}"
        self.ui.info(f"Downloading {url} ...")
        with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - fixed https URL
            data = response.read()
        with urllib.request.urlopen(url + ".sha256sum", timeout=60) as response:  # noqa: S310
            expected = response.read().decode().split()[0]
        if hashlib.sha256(data).hexdigest() != expected:
            raise DeployError(
                "the downloaded Helm doesn't match its published checksum; not using it"
            )
        target = Path(self.helm_bin)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / name
            archive.write_bytes(data)
            with tarfile.open(archive) as tar:
                member = tar.getmember(f"linux-{helm_arch()}/helm")
                extracted = tar.extractfile(member)
                if extracted is None:
                    raise DeployError("the Helm archive has no helm binary")
                target.write_bytes(extracted.read())
        target.chmod(0o755)

    # -- images ------------------------------------------------------------
    def cluster_name(self) -> str:
        context = self.answers["kubernetes"].get("context") or self.ctx.host.kube_context
        for prefix in ("k3d-", "kind-"):
            if context.startswith(prefix):
                return context[len(prefix) :]
        return context

    def deliver_images(self, images: dict) -> dict:
        """Makes locally built images visible to the cluster."""
        if self.answers["images"]["source"] == "registry":
            return images
        flavor = "k3s" if self.answers["target"] == "k3s" else self.ctx.host.kube_flavor
        if flavor == "k3s":
            tar = self.ctx.workdir.path / "images.tar"
            self.run.run(["docker", "save", "-o", str(tar), *images.values()], timeout=1800)
            try:
                self.run.run(["k3s", "ctr", "images", "import", str(tar)], timeout=1800)
            finally:
                if tar.exists():
                    tar.unlink()
            return images
        if flavor == "k3d":
            self.run.run(
                [
                    "k3d",
                    "image",
                    "import",
                    "-c",
                    self.cluster_name(),
                    *images.values(),
                ],
                timeout=1800,
            )
            return images
        if flavor == "kind":
            for image in images.values():
                self.run.run(
                    ["kind", "load", "docker-image", "--name", self.cluster_name(), image],
                    timeout=1800,
                )
            return images
        registry = (self.answers["images"].get("push_registry") or "").rstrip("/")
        if not registry:
            raise DeployError(
                "the cluster can't see images built on this host; set images.push_registry "
                "(a registry the cluster can pull from) or use images.source=registry"
            )
        pushed = {}
        for role, image in images.items():
            remote = f"{registry}/swarmforge-{role}:{image.rsplit(':', 1)[-1]}"
            self.run.run(["docker", "tag", image, remote])
            self.run.run(["docker", "push", remote], timeout=1800)
            pushed[role] = remote
        return pushed

    def resolve_images(self) -> dict:
        images = super().resolve_images()
        if config.test_idp_enabled(self.answers):
            images["samba"] = self.samba_image()
        return self.deliver_images(images)

    def samba_image(self) -> str:
        """The test Samba image (deploy/test-idp/samba): from the registry
        next to the api image, or built here, tagged by its own files."""
        if self.answers["images"]["source"] == "registry":
            return testidp.registry_samba_image(self.answers)
        context = self.ctx.repo / "deploy" / "test-idp" / "samba"
        digest = hashlib.sha256()
        for path in sorted(p for p in context.rglob("*") if p.is_file()):
            digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
        image = f"swarmforge/test-samba:{digest.hexdigest()[:12]}"
        if not self.run.dry_run and self.run.ok(["docker", "image", "inspect", image]):
            self.ui.info(f"The test Samba image for this source is already built ({image}).")
        else:
            self.ui.info("Building the test Samba image...")
            self.run.run(["docker", "build", "-t", image, str(context)], timeout=3600)
        return image

    # -- cert-manager --------------------------------------------------------
    def ensure_cert_manager(self) -> None:
        if self.answers["tls"]["mode"] != "letsencrypt" or self.run.dry_run:
            return
        if self.kubectl_out("get", "crd", "issuers.cert-manager.io", "-o", "name"):
            return
        if not self.ui.confirm(
            f"Let's Encrypt on Kubernetes needs cert-manager, which isn't in this cluster. "
            f"Install cert-manager {CERT_MANAGER_VERSION} (its "
            "official manifest, namespace cert-manager)?",
            False,
            assume=bool(self.answers["kubernetes"].get("install_cert_manager")),
        ):
            raise DeployError(
                "install cert-manager (or choose another TLS option) and run the installer again"
            )
        url = (
            f"https://github.com/cert-manager/cert-manager/releases/download/"
            f"{CERT_MANAGER_VERSION}/cert-manager.yaml"
        )
        self.kubectl("apply", "-f", url, timeout=600)
        self.kubectl(
            "-n",
            "cert-manager",
            "rollout",
            "status",
            "deploy/cert-manager-webhook",
            "--timeout=300s",
            timeout=330,
        )

    # -- deploy ------------------------------------------------------------
    @property
    def values_path(self) -> Path:
        return self.ctx.workdir.path / "kubernetes" / "values.json"

    def target_ip(self) -> str:
        return self.answers["host_ip"]

    def write_values(self, keycloak_ip: str | None = None, test_idp_ca: bool = False) -> Path:
        values = render.helm_values(
            self.answers,
            self.ctx.state,
            self.ctx.images,
            target_ip=self.target_ip(),
            secrets=self.ctx.secrets,
            keycloak_ip=keycloak_ip,
            test_idp_ca=test_idp_ca,
        )
        write_private(self.values_path, render.to_json(values))
        return self.values_path

    def deploy(self) -> None:
        self.ensure_helm()
        self.ensure_cert_manager()
        self.apply({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": self.namespace}})
        self.apply(render.kubernetes_secret(self.answers, self.ctx.secrets, self.namespace))
        certs = self.ctx.workdir.certs
        if self.answers["tls"]["mode"] in ("existing", "internal") and not self.run.dry_run:
            self.apply(tls_secret(self.namespace, certs / "tls.crt", certs / "tls.key"))
        keycloak_ip, test_idp_ca = self.prepare_test_idp()
        values = self.write_values(keycloak_ip, test_idp_ca)
        chart = self.ctx.repo / "deploy" / "helm" / "swarmforge"
        self.ui.info("Installing the Helm release (Zitadel's first start takes a few minutes)...")
        try:
            self.helm(
                "upgrade",
                "--install",
                RELEASE,
                str(chart),
                "--namespace",
                self.namespace,
                "-f",
                str(values),
                "--wait",
                "--timeout",
                "25m",
                timeout=1800,
            )
        except CommandError as exc:
            raise DeployError(str(exc)) from exc

    def test_idp_ca_pem(self) -> str | None:
        """The CA that signed the stack's certificate, for Zitadel to trust
        Keycloak's (none needed for Let's Encrypt)."""
        tls = self.answers["tls"]
        if tls["mode"] == "internal":
            path = self.ctx.workdir.certs / "ca.crt"
        elif tls["mode"] == "existing" and tls.get("ca_file"):
            path = Path(tls["ca_file"])
        else:
            return None
        return path.read_text() if path.exists() else None

    def prepare_test_idp(self) -> tuple[str | None, bool]:
        """Before Helm: the Service Zitadel reaches the test Keycloak
        through, and the CA it trusts it with (installer/testidp.py). Both
        are removed again when the test IdPs are turned off. Returns the
        Service's cluster address and whether the CA is there."""
        ns = self.namespace
        if not config.test_idp_enabled(self.answers):
            for kind, name in (
                ("service", testidp.KEYCLOAK_GATEWAY_SERVICE),
                ("configmap", testidp.CA_CONFIGMAP),
            ):
                self.kubectl("-n", ns, "delete", kind, name, "--ignore-not-found", check=False)
            return None, False
        self.apply(testidp.keycloak_gateway_service(self.answers, ns))
        ca = None if self.run.dry_run else self.test_idp_ca_pem()
        if ca:
            self.apply(testidp.ca_configmap(ns, ca))
        else:
            self.kubectl(
                "-n",
                ns,
                "delete",
                "configmap",
                testidp.CA_CONFIGMAP,
                "--ignore-not-found",
                check=False,
            )
        if self.run.dry_run:
            return None, bool(ca)
        address = self.kubectl_out(
            "-n",
            ns,
            "get",
            "service",
            testidp.KEYCLOAK_GATEWAY_SERVICE,
            "-o",
            "jsonpath={.spec.clusterIP}",
        )
        if not address:
            raise DeployError(
                f"the Service {testidp.KEYCLOAK_GATEWAY_SERVICE} has no cluster address; "
                "Zitadel couldn't reach the test Keycloak"
            )
        return address, bool(ca)

    def health_address(self) -> str:
        if self.answers["target"] == "kubernetes" and self.ctx.host.kube_flavor not in (
            "k3d",
            "kind",
        ):
            address = self.kubectl_out(
                "-n",
                self.namespace,
                "get",
                "ingress",
                RELEASE,
                "-o",
                "jsonpath={.status.loadBalancer.ingress[0].ip}",
            )
            if address:
                return address
        return self.answers["host_ip"]

    def dns_address(self) -> str | None:
        if self.answers["dns"]["mode"] != "internal" or self.run.dry_run:
            return None
        address = self.kubectl_out(
            "-n",
            self.namespace,
            "get",
            "service",
            "swarmforge-dns",
            "-o",
            "jsonpath={.spec.clusterIP}",
        )
        return address or None

    # -- seed ------------------------------------------------------------
    def read_admin_pat(self) -> str:
        for _ in range(30):
            result = self.run.run(
                [
                    *self.kubectl_base(),
                    "-n",
                    self.namespace,
                    "exec",
                    "deploy/zitadel",
                    "-c",
                    "login",
                    "--",
                    "cat",
                    "/zitadel/bootstrap/admin.pat",
                ],
                env=self.env,
                check=False,
                mutating=False,
                merge_stderr=False,
                log_output=False,
            )
            token = (result.stdout or "").strip()
            if result.returncode == 0 and token:
                self.run.add_secrets([token])
                return token
            time.sleep(5)
        raise DeployError(
            "Zitadel's one-time admin token isn't there. It's written only on Zitadel's very "
            "first start; if this database was set up before, run deploy/seed_admin_org.py by "
            "hand (see its instructions)."
        )

    def seed(self) -> dict:
        token = self.read_admin_pat()
        script = (
            "export ZITADEL_SEED_ISSUER=http://zitadel:8080 "
            f"ZITADEL_SEED_HOST={self.answers['dns']['auth_host']}; " + SEED_SHELL
        )
        result = self.run.run(
            [
                *self.kubectl_base(),
                "-n",
                self.namespace,
                "exec",
                "-i",
                "deploy/api",
                "-c",
                "api",
                "--",
                "sh",
                "-c",
                script,
                "seed",
                *seed_args(self.answers),
            ],
            env=self.env,
            input_text=token + "\n",
            check=False,
            log_output=False,
        )
        if result.returncode != 0:
            raise DeployError(
                "the seed step failed:\n" + self.run.redact(result.stdout or "")[-2000:]
            )
        return parse_seed_output(result.stdout)

    def configure_email(self, args: list[str], password: str) -> None:
        token = self.admin_token()
        script = (
            "export ZITADEL_SEED_ISSUER=http://zitadel:8080 "
            f"ZITADEL_SEED_HOST={self.answers['dns']['auth_host']}; " + EMAIL_SHELL
        )
        result = self.run.run(
            [
                *self.kubectl_base(),
                "-n",
                self.namespace,
                "exec",
                "-i",
                "deploy/api",
                "-c",
                "api",
                "--",
                "sh",
                "-c",
                script,
                "smtp",
                *args,
            ],
            env=self.env,
            input_text=token + "\n" + password + "\n",
            check=False,
            log_output=False,
        )
        self.ui.say(self.run.redact(result.stdout or "").rstrip())
        if result.returncode != 0:
            raise DeployError("the email setup step failed (see above)")

    def run_members_setup(self, args: list[str], input_text: str):
        return self._exec_in_api(MEMBERS_SHELL, "members", args, input_text)

    def run_admin_api_setup(self, kind: str, args: list[str], input_text: str):
        return self._exec_in_api(adminapi.shell(kind), "admin-api", args, input_text)

    def run_sso_setup(self, args: list[str], input_text: str):
        return self._exec_in_api(SSO_SHELL, "sso", args, input_text)

    def _exec_in_api(self, shell: str, name: str, args: list[str], input_text: str):
        script = (
            "export ZITADEL_SEED_ISSUER=http://zitadel:8080 "
            f"ZITADEL_SEED_HOST={self.answers['dns']['auth_host']}; " + shell
        )
        return self.run.run(
            [
                *self.kubectl_base(),
                "-n",
                self.namespace,
                "exec",
                "-i",
                "deploy/api",
                "-c",
                "api",
                "--",
                "sh",
                "-c",
                script,
                name,
                *args,
            ],
            env=self.env,
            input_text=input_text,
            check=False,
            merge_stderr=False,
            log_output=False,
            timeout=300,
        )

    # -- rollback / status -----------------------------------------------------
    def revision(self) -> int:
        out = self.run.output(
            [self.helm_bin, "status", RELEASE, "-n", self.namespace, "-o", "json"], env=self.env
        )
        try:
            return int(json.loads(out)["version"]) if out else 0
        except (ValueError, KeyError):
            return 0

    def snapshot(self) -> dict:
        return {"images": dict(self.ctx.images), "helm_revision": self.revision()}

    def diagnostics(self) -> str:
        ns = self.namespace
        pods = self.kubectl_out("-n", ns, "get", "pods", "-o", "wide")
        events = self.kubectl_out("-n", ns, "get", "events", "--sort-by=.lastTimestamp")
        parts = [pods, "\n".join(events.splitlines()[-30:])]
        for pod, container, restarted in failing_containers(
            self.kubectl_out("-n", ns, "get", "pods", "-o", "json")
        ):
            args = ["-n", ns, "logs", pod, "-c", container, "--tail", "40"]
            if restarted:
                args.append("--previous")
            logs = self.kubectl_out(*args)
            if logs:
                parts.append(f"--- logs of {pod}/{container}:\n{logs}")
        return "\n".join(parts)

    def rollback(self, previous: dict | None) -> None:
        if previous and previous.get("helm_revision"):
            self.ui.info(
                f"Going back to Helm revision {previous['helm_revision']}, "
                "the last one that worked..."
            )
            self.helm(
                "rollback",
                RELEASE,
                str(previous["helm_revision"]),
                "-n",
                self.namespace,
                "--wait",
                "--timeout",
                "15m",
                check=False,
                timeout=1000,
            )
        elif self.revision():
            self.ui.info(
                "Removing the release this first install created (data volumes are kept)..."
            )
            self.helm("uninstall", RELEASE, "-n", self.namespace, check=False, timeout=600)

    def status(self) -> None:
        self.ui.say(self.kubectl_out("-n", self.namespace, "get", "pods,svc,ingress"))

    def uninstall(self, purge: bool) -> None:
        self.helm(
            "uninstall", RELEASE, "-n", self.namespace, check=False, timeout=600, capture=False
        )
        if purge:
            self.kubectl(
                "delete",
                "namespace",
                self.namespace,
                "--wait=true",
                check=False,
                timeout=900,
                capture=False,
            )
