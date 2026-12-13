"""Phase 5 — security and compliance building blocks.

- `redaction`: strips secret-looking values out of log lines and error
  text before they're written anywhere.
- `audit`: the append-only, hash-chained audit log of security-relevant
  actions (`audit_events`), and the helpers that write to it.
- `tool_policy`: an org's rules for which tools its swarms may use.
- `sandbox`: how a tool call is executed — time and output limits for
  every tool, and a separate, resource-limited process for third-party
  plugin tools.
- `headers`: standard HTTP security headers on API responses.
- `secrets_cli`: status and key rotation for encrypted stored secrets.

Stored-secret encryption itself stays in `app/api/secrets.py`, where the
rest of the code already imports it from.
"""
