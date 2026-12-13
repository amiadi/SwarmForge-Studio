"""SwarmForge Studio installer.

A guided, repeatable installer that detects what the host already runs
(Docker, Docker Swarm, k3s or another Kubernetes cluster), asks only what
it can't work out by itself (DNS, TLS, Postgres), and deploys the whole
stack. Standard library only, so it runs on a bare host with nothing but
Python 3.8+ — see install.sh and docs/deployment/README.md.
"""

__version__ = "0.1.0"
