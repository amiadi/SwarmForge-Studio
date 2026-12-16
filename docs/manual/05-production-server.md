# 5. Going live on a real server with a domain

**Status: TBD.** This chapter will be written in stage 5 of the plan,
when SwarmForge is installed and checked on a real server with a public
domain. Until then, chapters 2 and 3 describe the installer as CI tests
it, with the system's own DNS and certificate authority.

## Planned contents

- **Choosing and preparing the server**: size, operating system,
  kernel version for the tool sandbox, firewall ports. *TBD.*
- **The domain**: the DNS records for the API, sign-in, Grafana and
  Temporal UI hosts, and checking them before the install. *TBD.*
- **Certificates**: Let's Encrypt on a real server, or your own
  certificate, and how renewal is checked. *TBD (untested today).*
- **Postgres in production**: the system's own Postgres with backups,
  or an external server with TLS. *TBD (external Postgres untested
  today).*
- **Email**: a mail server that suits production volumes and a sender
  address on your own domain. *TBD.*
- **Alert recipients**: email (Grafana's own mail server), Slack or a
  webhook, checked with a real alert. *TBD (untested today).*
- **Model servers**: reaching a self-hosted vLLM or Ollama server from
  the installation, and a real vLLM check. *TBD.*
- **Slack and Atlassian apps**: registering the platform's apps for
  personal connections, with the real redirect addresses. *TBD
  (untested against the real services today).*
- **Hardening checklist**: HSTS, who can reach Grafana and the Temporal
  UI, the first admin's password and MFA, backups of the work
  directory. *TBD.*
- **The go-live test run**: chapter 15's checklist on the real server,
  with its results. *TBD.*
