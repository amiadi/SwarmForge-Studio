# SOC 2 control mapping

This maps the SOC 2 Trust Services Criteria (Security, plus parts of
Availability and Confidentiality) to what SwarmForge Studio provides.
It is a starting point for an operator's own control set and for
answering security questionnaires, **not a claim of compliance**. A SOC
2 report covers an organisation's operation of a system over time,
which the software alone can't provide.

Legend: **Product** = provided by SwarmForge Studio. **Partial** =
some support, more needed. **Operator** = the deploying organisation's
responsibility. **Gap** = not yet available.

| Criterion | Topic | Status | How |
| --- | --- | --- | --- |
| CC1, CC2 | Control environment, communication | Operator | Policies, training, security contact. [SECURITY.md](../../SECURITY.md) covers reporting for the project itself |
| CC3 | Risk assessment | Partial | [Threat model](overview.md) for the software; the operator assesses their deployment |
| CC4 | Monitoring of controls | Partial | Audit chain verify endpoint, `secrets_cli status` exit code, `AUDIT WRITE FAILED` alerts. Dashboards and alerting are Phase 6 |
| CC5 | Control activities | Partial | Tool policies, role checks; operator defines procedures |
| CC6.1 | Logical access, encryption | Product | OIDC tokens, role checks, org isolation, Fernet encryption at rest, key ring |
| CC6.2, CC6.3 | User provisioning and removal, least privilege | Partial | Roles in Zitadel; org admins control tool policies. Access reviews are Operator |
| CC6.6 | Protection against external threats | Partial | Webhook signatures, rate limits, security headers. TLS, WAF and network controls are Operator |
| CC6.7 | Data in transit | Operator | Terminate TLS in front of the API; providers are called over HTTPS |
| CC6.8 | Unauthorised or malicious software | Partial | Plugin isolation with a kernel sandbox (files and network) per tenant, tool policies with host allowlists, Dependabot. VM-level isolation of hostile code is a Gap |
| CC7.1 | Vulnerability detection | Partial | Dependabot, CI lint and type checks. Code scanning and container scanning are Gap (Phase 6) |
| CC7.2 | Monitoring for anomalies | Partial | Audit log with denied and failed outcomes. Alerting is Operator / Phase 6 |
| CC7.3 – CC7.5 | Incident response and recovery | Operator | Audit log supports investigation; procedures are the operator's |
| CC8.1 | Change management | Partial | Pull requests, CI on every change, migrations. Approval rules are Operator |
| CC9.2 | Vendor management | Operator | LLM providers and connected services are the operator's sub-processors ([Data inventory](data-inventory.md)) |
| A1.2 | Backups and recovery | Operator | Back up Postgres (and the key ring, separately) |
| C1.1 | Confidential information | Partial | Encryption of stored credentials, redaction in logs. Run credentials in Temporal history are a known gap |
| C1.2 | Disposal | Gap | No automated retention or deletion yet |

## Common questionnaire answers

| Question | Answer |
| --- | --- |
| Is customer data encrypted at rest? | Stored credentials are encrypted with Fernet. Other data relies on the operator's disk or database encryption |
| Are encryption keys rotated? | Supported with a key ring and a re-encryption tool ([Key management](key-management.md)); the schedule is the operator's |
| Is there an audit trail? | Yes, append-only and hash-chained, per org, with an admin API ([Audit log](audit-log.md)) |
| Is tenant data isolated? | Logically, by org id on every query, with tests. Not physically separated |
| How is third-party code contained? | Tool policies, declared permissions, limits, process isolation, and a kernel sandbox that limits each call to its own directory and to allowed public hosts, separately per organization and personal user ([Tool execution](tool-execution.md)) |
| Is SSO / MFA supported? | Through Zitadel, configured by the operator |

## Left for later phases

- Encrypting Temporal payloads (run credentials in workflow history).
- A VM-level sandbox backend (gVisor, Firecracker) for hostile tools,
  and a network policy for the worker in the Helm chart.
- Retention and deletion jobs.
- Secret-manager adapters (Vault, cloud KMS).
- Code and container image scanning, alerting and dashboards (Phase 6).
