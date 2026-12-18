# 5. Going live on a real server with a domain

**Status: TBD.** This chapter will be written in stage 5 of the plan,
when SwarmForge is installed and checked on a real server with a public
domain. Until then, chapters 2 and 3 describe the installer as CI tests
it, with the system's own DNS and certificate authority.

## Checked on an on-premises server (December 2026)

Before the public-domain install, SwarmForge was installed on a real
on-premises Linux server on a home network, beside a development stack
and a separate k3d test install, with neither touched. This is the
install that chapters 2 and 3 describe, run by hand instead of in CI.

- **Answers**: `target: compose`, the system's own DNS zone on the
  server's LAN address and port 53, the system's own CA, the bundled
  Postgres, monitoring on with 14 days kept, email off, images built on
  the server, `allow_host_changes: false`.
- **Before the install**: ports 80 and 443 free on every address, port
  53 free on the LAN address (the host's own resolver listens only on
  127.0.0.53, so the two don't clash), no earlier work directory, and
  Docker with Compose v2.
- **Result**: `./install.sh` ended with exit code 0 in about two
  minutes. The install took about 5 GB of disk, with monitoring.
- **Host DNS left alone**: the server's own lookups were not changed, so
  the command-line checks used `curl --resolve` for the four hostnames,
  as CI does.
- **Checks**: `readyz`, `check_members.sh`, `check_sso.sh`,
  `check_web.sh` and `check_observability.sh` all passed, run the way
  the compose job in `.github/workflows/deploy.yml` runs them.
- **In the browser**: the first admin signed in and was asked to change
  the password; Grafana and the Temporal UI opened with the one sign-in
  as a system admin; a team was created and a member added; a new
  private swarm was shared with that team from its access panel; a
  personal API key was shown once; and a full run used a local Ollama
  model.
- **Keep the first admin's password safe**: the installer prints it once
  in its summary. On this server it was moved to a file in the work
  directory that only the server's user can read.

Not checked there yet: email through a real mail server (the install
was later re-run with Gmail as the system mail, and whether invitations
arrive is still open), and everything listed below.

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
