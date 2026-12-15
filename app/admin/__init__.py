"""The system admin API's back ends: Zitadel's instance settings and who
is a system admin (zitadel.py), Grafana's monitoring and alert
recipients (grafana.py), Temporal's namespace and workflows
(temporal.py). The HTTP side is app/api/routers/admin.py
(`/v1/admin/*`, system admins only); docs/deployment/admin-api.md.

Each back end calls the tool's own API with a service credential of
its own, read from a file on every call, never with a person's
password, and says plainly when that credential isn't set up
(`AdminNotConfigured`, answered as 501) or the tool refused
(`UpstreamError`, answered as 502 with the tool's short message).
"""
