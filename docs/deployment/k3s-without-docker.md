# k3s without Docker

`scripts/k3s_deploy.sh` builds the images inside k3s and deploys them. It
needs `kubectl` access to the cluster, Helm, Python 3, `curl` and `git`;
no Docker, and no root on the host. It is made for a single-node k3s that
was installed once already and has an answers file.

```bash
scripts/k3s_deploy.sh build  [git ref]   # images only
scripts/k3s_deploy.sh deploy [git ref]   # images, database backup, deploy
scripts/k3s_deploy.sh status
```

With no ref it uses the working tree as it is, uncommitted changes
included. An image that is already in the registry isn't built again.

## What it adds to the cluster

Everything is in the namespace `swarmforge-build`
([registry.yaml](../../scripts/k3s/registry.yaml) and
[builder.yaml](../../scripts/k3s/builder.yaml)):

- **registry** keeps the images on a volume. It has no sign-in, so it
  listens only on the node's own `127.0.0.1:5001`, and inside the cluster
  only the builder may reach it. Keep it: k3s pulls from it again if its
  own copy of an image is cleaned up.
- **builder** is rootless BuildKit. It runs only during a build. It isn't
  privileged, but it does run without the seccomp and AppArmor profiles,
  which rootless BuildKit needs.

## What a deploy does

1. Builds what's missing, tagged by a hash of the source.
2. Saves all the databases to `~/.swarmforge/backups/` (readable only by
   you), and stops if the backup isn't complete.
3. Runs `./install.sh` with the new images. The installer's own look for
   Docker is pointed at an address that doesn't exist, so its warning
   that Docker didn't answer is expected.
4. Saves the new image names to `~/.swarmforge/k3s-answers.json`, only if
   the deploy succeeded.

## Limits

- A failed deploy rolls back the Helm release, not the databases. Restore
  those from the backup by hand; that hasn't been tested.
- The backup expects the system's own Postgres (`postgres-0`).
- Old images and backups aren't deleted. The volumes ask for 20 GB each,
  but k3s's `local-path` storage doesn't enforce that.
- On a cluster with several nodes only the registry's own node can pull.
