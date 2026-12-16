# 12. The web interface: the admin area

**Status: TBD.** This chapter will be written in stage 4 of the plan,
when the admin area is built into the same web interface as chapter
11, replacing the `/admin/deployment` page. Until then, system
administrators use the system admin API (chapter 10), Grafana and the
Temporal UI.

The goal: system administrators run the whole deployment (Zitadel,
Temporal, Grafana and the rest) from the same interface everyone else
uses, without switching between each tool's own console.

## Planned contents

- **Who sees the admin area**: system administrators only, and how the
  role is granted from it. *TBD.*
- **Overview**: the state of every part and what needs attention.
  *TBD.*
- **Sign-in and identity**: sign-in methods, MFA, passkeys, Google and
  Microsoft sign-in. *TBD.*
- **System administrators**: granting and taking back the role. *TBD.*
- **Email**: the mail server for invitations and its test. *TBD.*
- **Monitoring**: health, alert rules, recipients, charts, and links
  into Grafana. *TBD.*
- **Workflows**: Temporal's namespace and retention, listing,
  inspecting, cancelling and terminating runs, links into the Temporal
  UI. *TBD.*
- **Deployment settings**: addresses and anything that today needs the
  `/admin/deployment` page or a re-run of the installer. *TBD.*
- **Tests for the admin area** after a deployment, to add to
  chapter 15. *TBD.*
