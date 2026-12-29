# Appendix A. Where each setting is documented

Settings are documented once, next to the feature they belong to. This
index says where to look.

| Area | Settings | Documented in |
| --- | --- | --- |
| Installer answers | `target`, `dns`, `tls`, `postgres`, `ports`, `images`, `kubernetes`, `observability`, `system_tools`, `admin`, `email`, `test_idp`, `seed`, `allow_host_changes` | [Deploying](../deployment/README.md#the-answers-file), [`answers.example.json`](../deployment/answers.example.json) |
| The work directory | `answers.json`, `secrets.json`, `state.json`, `install.log`, `certs/` | [Deploying](../deployment/README.md#the-work-directory) |
| Sign-in and tokens | `SWARMFORGE_ZITADEL_ISSUER`, `SWARMFORGE_ZITADEL_JWKS_URL`, `SWARMFORGE_ZITADEL_EXTRA_ISSUERS`, `SWARMFORGE_PLATFORM_ORG_ID` | [Technical reference: configuration](../technical-reference.md#configuration-appapiconfigpy) |
| Members and invitations | `SWARMFORGE_ZITADEL_API_TOKEN_PATH`, `SWARMFORGE_ZITADEL_API_URL`, `SWARMFORGE_MEMBER_INVITES`, `SWARMFORGE_ZITADEL_PUBLIC_URL`, `SWARMFORGE_ZITADEL_INVITE_URL`, `SWARMFORGE_MEMBERS_RENEW_DAYS`; Helm `members.*` | [Org members](../technical-reference.md#org-members-v1members), [the members guide](../deployment/members.md) |
| Email | answers `email.*`; Helm `email.*`; `SWARMFORGE_SMTP_PASSWORD` | [The email guide](../deployment/email.md) |
| System admin API | `SWARMFORGE_ZITADEL_ADMIN_TOKEN_PATH`, `SWARMFORGE_SYSTEM_PROJECT_ID`, `SWARMFORGE_SYSTEM_ADMIN_SYNC_SECONDS`, `SWARMFORGE_GRAFANA_API_URL`, `SWARMFORGE_GRAFANA_TOKEN_PATH`, `SWARMFORGE_GRAFANA_EMAIL_ENABLED`, `SWARMFORGE_ALERT_RELAY_URL`, `SWARMFORGE_TEMPORAL_NAMESPACE`; Helm `adminApi.*` | [The admin API guide](../deployment/admin-api.md#settings) |
| One sign-in for the system tools | answers `system_tools.*`; Helm `sso.*`; `SWARMFORGE_GRAFANA_URL`, `SWARMFORGE_TEMPORAL_UI_URL` | [The single sign-on guide](../deployment/sso.md) |
| Runs and live events | `SWARMFORGE_RUN_EVENTS_POLL_SECONDS`, `SWARMFORGE_RUN_EVENTS_HEARTBEAT_SECONDS`, `SWARMFORGE_RUN_EVENT_MAX_CHARS`, `SWARMFORGE_RUN_EVENTS_DETAIL` | [Live agent events](../technical-reference.md#live-agent-events) |
| Agent turns | `SWARMFORGE_MAX_TURN_TIMEOUT_SECONDS` (API and worker); Helm `maxTurnTimeoutSeconds` | [Chapter 11](11-web-interface.md), [Technical reference](../technical-reference.md) |
| Web interface | `SWARMFORGE_WEB_CLIENT_ID`, `SWARMFORGE_WEB_DIR`; Helm `api.webClientId` | [Chapter 11](11-web-interface.md#deploying-the-interface), [the single sign-on guide](../deployment/sso.md#the-web-interface) |
| Rate limits | `SWARMFORGE_API_RATE_LIMIT_PER_MINUTE`, `SWARMFORGE_WEBHOOK_RATE_LIMIT_PER_MINUTE` | [API / SaaS layer](../technical-reference.md#api--saas-layer-appapi) |
| Encryption | `SWARMFORGE_SECRETS_KEYS`, `SWARMFORGE_SECRETS_KEYS_FILE`, `SWARMFORGE_TEMPORAL_PAYLOAD_KEYS`, `SWARMFORGE_TEMPORAL_PAYLOAD_ENCRYPTION` | [Key management](../security/key-management.md) |
| Tools and sandbox | `SWARMFORGE_TOOL_*`, `SWARMFORGE_PLUGIN_TOOL_ISOLATION` | [Tool execution](../security/tool-execution.md), [Security configuration](../technical-reference.md#configuration-1) |
| Response headers | `SWARMFORGE_SECURITY_HEADERS`, `SWARMFORGE_HSTS_MAX_AGE_SECONDS` | [Security configuration](../technical-reference.md#configuration-1) |
| Personal connections | `SWARMFORGE_PUBLIC_BASE_URL`, `SWARMFORGE_INTEGRATION_REDIRECT_ALLOWLIST`, `SWARMFORGE_SLACK_*`, `SWARMFORGE_ATLASSIAN_*` | [Personal service connections](../technical-reference.md#configuration) |
| Monitoring | answers `observability.*`; Helm `observability.*`; `OTEL_EXPORTER_OTLP_*`, `SWARMFORGE_LOKI_URL`, `SWARMFORGE_TEMPORAL_METRICS_BIND`, `SWARMFORGE_LOG_FORMAT`, `SWARMFORGE_LOG_LEVEL` | [The monitoring guide](../observability/README.md) |
| Development stack | `SWARMFORGE_EXTERNAL_HOST`, `SWARMFORGE_EXTRA_DOMAINS`, `SWARMFORGE_LOGIN_CLIENT_ID`, the Zitadel system key | [Chapter 4](04-dev-stack.md), the header of `scripts/dev_stack_up.sh` |
| Helm chart | every value | `deploy/helm/swarmforge/values.yaml` |
