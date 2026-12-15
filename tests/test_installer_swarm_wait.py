"""After a `docker stack deploy --detach=true`, the installer waits until
Swarm has finished replacing tasks, so health checks and later steps talk
to the new ones."""

from __future__ import annotations

from types import SimpleNamespace

from installer.targets import docker


class FakeRunner:
    def __init__(self, states: list[str]) -> None:
        self.dry_run = False
        self.states = list(states)
        self.calls = 0

    def output(self, args, **kwargs) -> str:
        if args[:3] == ["docker", "service", "ls"]:
            return "id1\nid2"
        self.calls += 1
        state = self.states.pop(0) if self.states else "completed"
        return f"swarmforge_grafana {state}\nswarmforge_api "


class FakeUI:
    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warn(self, text: str) -> None:
        self.warnings.append(text)


def make_target(runner: FakeRunner) -> tuple[docker.SwarmTarget, FakeUI]:
    target = docker.SwarmTarget.__new__(docker.SwarmTarget)
    ui = FakeUI()
    target.run = runner
    target.ui = ui
    target.ctx = SimpleNamespace()
    return target, ui


def test_waits_until_no_service_is_updating(monkeypatch):
    monkeypatch.setattr(docker.time, "sleep", lambda _s: None)
    runner = FakeRunner(["updating", "updating", "completed"])
    target, ui = make_target(runner)
    target.wait_for_updates()
    assert runner.calls == 3
    assert ui.warnings == []


def test_rollback_in_progress_counts_as_busy():
    runner = FakeRunner(["rollback_started"])
    target, _ = make_target(runner)
    assert target.updating_services() == ["swarmforge_grafana"]


def test_gives_up_with_a_warning_after_the_timeout(monkeypatch):
    clock = iter(range(0, 10_000, 100))
    monkeypatch.setattr(docker.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(docker.time, "sleep", lambda _s: None)
    runner = FakeRunner(["updating"] * 50)
    target, ui = make_target(runner)
    target.wait_for_updates(timeout=300)
    assert ui.warnings and "swarmforge_grafana" in ui.warnings[0]


def test_dry_run_does_not_wait():
    runner = FakeRunner(["updating"])
    runner.dry_run = True
    target, _ = make_target(runner)
    target.wait_for_updates()
    assert runner.calls == 0
