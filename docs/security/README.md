# Security in SwarmForge Studio

This folder describes how SwarmForge Studio protects the data and
credentials it handles, what it records, how it limits what agent tools
can do, and where the gaps are. It is written to help a self-hosting
team answer an enterprise security questionnaire or prepare for a
SOC 2 audit. **SwarmForge Studio itself is not SOC 2 certified, and
running it does not make a deployment compliant.** Controls such as
access reviews, backups, incident response and vendor management are
the operator's to run.

| Document | What it covers |
| --- | --- |
| [Overview and threat model](overview.md) | Trust boundaries, what each control defends against, known limits |
| [Data inventory and data flow](data-inventory.md) | What data is stored where, how it's protected, how long it's kept |
| [Key management](key-management.md) | The encryption key ring and how to rotate keys |
| [Audit log](audit-log.md) | What's recorded, how tampering is detected, how to read and anchor it |
| [Tool execution](tool-execution.md) | Org tool policies, permissions, timeouts and process isolation |
| [SOC 2 control mapping](soc2-control-mapping.md) | Trust Services Criteria mapped to what exists, what's partial and what's left to the operator |

To report a vulnerability, see [SECURITY.md](../../SECURITY.md).
