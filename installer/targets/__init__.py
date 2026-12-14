"""Deployment targets. All take the same answers and secrets."""

from __future__ import annotations

from installer.targets.base import Context, DeployError, Target


def make_target(ctx: Context) -> Target:
    target = ctx.answers["target"]
    if target == "compose":
        from installer.targets.docker import ComposeTarget

        return ComposeTarget(ctx)
    if target == "swarm":
        from installer.targets.docker import SwarmTarget

        return SwarmTarget(ctx)
    if target in ("k3s", "kubernetes"):
        from installer.targets.kubernetes import KubernetesTarget

        return KubernetesTarget(ctx)
    raise ValueError(f"unknown target {target!r}")


__all__ = ["Context", "DeployError", "Target", "make_target"]
