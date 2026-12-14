#!/bin/sh
# SwarmForge Studio installer.
#
#   ./install.sh                     guided install (asks what it needs)
#   ./install.sh --answers a.json --non-interactive    fully automatic
#   ./install.sh status | render | uninstall [--purge]
#
# Needs only Python 3.8+ (standard library). Every command it runs is
# logged in the work directory (~/.swarmforge by default), secrets
# redacted. See docs/deployment/README.md.
set -eu

DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)

PYTHON=""
for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then
        if "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' 2>/dev/null; then
            PYTHON=$candidate
            break
        fi
    fi
done

if [ -z "$PYTHON" ]; then
    echo "The SwarmForge installer needs Python 3.8 or newer." >&2
    echo "Install it first, e.g.:  sudo apt-get install -y python3   or   sudo dnf install -y python3" >&2
    exit 1
fi

PYTHONPATH="$DIR${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH
exec "$PYTHON" -m installer "$@"
