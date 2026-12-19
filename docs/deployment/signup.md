# Sign-up

People can create their own SwarmForge account from the sign-in page,
without an admin inviting them. Sign-up is **off** unless you turn it on.

There are two kinds, and you choose which to offer:

- **Individual**: an account of their own. They work in their personal
  space: their own swarms, keys and runs, seen by no one else. They can
  still be invited to an organization later.
- **Organization**: a new organization with them as its first admin.
  They invite the rest of the organization and can hand the admin role
  over, like any admin.

There's no payment.

## What a person goes through

1. They fill in their first and last name, their email address, for an
   organization its name, and they accept the terms of use and the
   privacy notice.
2. The page tells them to look in their mailbox. It says the same whether
   or not the address already had an account, so nobody can use the form
   to find out who is registered. For an address that already has an
   account, nothing is created and no mail is sent.
3. Zitadel emails them an invitation. They open the link and choose a
   password. That proves the address is theirs; until then the account
   can't sign in.

An organization's name has to be free: a taken name is refused, and
nothing is made.

## Turning it on

In the installer's answers file:

```json
"signup": {
  "enabled": true,
  "kinds": ["individual", "org"],
  "terms_url": "https://example.com/terms",
  "privacy_url": "https://example.com/privacy",
  "terms_version": "1"
}
```

Then run the installer again. What it needs:

- **Email.** Zitadel has to send the invitation (answers `email`, see
  [invitation emails](email.md)). While invitations are handed out as
  links instead, sign-up stays closed: the link would go to whoever filled
  in the form.
- **The terms and the privacy notice.** Both addresses, on `https://`.
  Write and host these documents yourself; SwarmForge doesn't provide
  them. When you change them, raise `terms_version`: people who signed up
  earlier accepted the version that was current then, and a sign-up page
  opened before the change has to be reloaded.
- **The system admin API's Zitadel account** ([admin API](admin-api.md)),
  which creates organizations, and the member-management account
  ([members](members.md)), which creates the accounts and sends the
  invitations. The installer sets up both.

For individuals, the installer also creates an organization in Zitadel
named "SwarmForge Individuals" to keep their accounts in. Nobody has a
role there: the API treats its people as belonging to no organization.
The installer keeps the organization's id and never looks it up by name,
so an organization someone else gave the same name never receives these
accounts. If such an organization already exists and this install
didn't create it, the installer stops that step and says so: rename or
remove it in Zitadel's console and run the installer again.

On Kubernetes with your own Helm values, set `api.signup` (`enabled`,
`kinds`, `individualsOrgId`, `termsUrl`, `privacyUrl`, `termsVersion`).
Without the installer, the API reads `SWARMFORGE_SIGNUP_ENABLED`,
`SWARMFORGE_SIGNUP_KINDS`, `SWARMFORGE_SIGNUP_INDIVIDUALS_ORG_ID`,
`SWARMFORGE_TERMS_URL`, `SWARMFORGE_PRIVACY_URL` and
`SWARMFORGE_TERMS_VERSION`.

## What's kept

- In Zitadel: the account (and the organization, with the SwarmForge
  project granted to it with the roles admin, editor and viewer; never
  the system admin role).
- In the audit log of the new account's space: `signup.individual` or
  `signup.org`, with the version of the terms accepted, the time and the
  address the request came from. A sign-up that Zitadel refused is logged
  in the platform's log as a failure, with Zitadel's message. A sign-up
  that fails halfway is undone: no organization or account is left
  behind.
- In the API's database (`signup_attempts`): for each sign-up that got
  past the protections, its kind, a keyed hash of the email address, the
  email domain, a keyed hash of the caller's address, what came of it,
  and for a new account its ids. Attempts that made nothing are deleted
  after two days.

## Protection from bots

A sign-up sends a mail and makes an account, so a program that fills in
the form could flood Zitadel with accounts and someone's mailbox with
invitations. These protections are always on while sign-up is on; none
of them sends the person to another site unless you choose an outside
check.

- **A small puzzle in the page.** Before it sends the form, the page
  asks the server for a puzzle and works it out: it searches for a
  number whose SHA-256 the server gave it (the same scheme as ALTCHA).
  It takes about a second for one person and adds up for a program
  sending thousands. The server signs each puzzle, it's good for 10
  minutes, and each answer works once.
- **Limits**, kept in the database so they hold with several API
  replicas: 10 sign-ups an hour per caller address, 3 a day per email
  address, 20 an hour per email domain and 50 an hour for the whole
  server. On top of that, 5 a minute per address and 30 a minute in
  total. A refused attempt doesn't count toward the limits.
- **Throwaway mail is refused.** A list of about 11,700 disposable-mail
  domains comes with SwarmForge (from the public CC0 list at
  github.com/disposable-email-domains), and you can add your own.
  Subdomains of a listed domain are refused too.
- **Only your domains, if you like.** List the email domains allowed to
  sign up, for example a company that lets only its own staff in.
- **Unfinished sign-ups are removed.** Until the person opens the
  invitation the account has no password, so it can't sign in or run
  anything. After 24 hours an account whose invitation nobody opened is
  deleted, and so is the organization it made, unless someone else has
  joined that organization since. The removal is written to the audit log
  as `signup.expired`. The check runs every hour.
- **An alert.** Grafana's "Sign-up: a burst of sign-ups" rule fires when
  more than 30 sign-up attempts, accepted or refused, arrive in 15
  minutes. The metric `swarmforge_signups_total` counts them by kind,
  outcome and reason (for example `limit_email` or `domain_blocked`).
- **An outside check, optional.** You can add Cloudflare Turnstile or
  Google reCAPTCHA. The page shows its widget and the server checks the
  answer with that service. This sends the person's browser to Cloudflare
  or Google, so it's off unless you turn it on.

No email address is kept for these checks: only a keyed hash of it (the
same address always gives the same hash, which says nothing without the
key) and its domain. The key comes from the secrets key ring; after you
rotate the keys the counts start again and puzzles handed out before the
rotation stop working.

In the installer's answers:

```json
"signup": {
  "allowed_domains": ["example.com"],
  "blocked_domains": ["spam.example"],
  "max_per_hour": 50
}
```

`max_per_hour` 0 means no hourly cap for the whole server. On Kubernetes
with your own values: `api.signup.allowedDomains`, `blockedDomains`
(comma-separated) and `maxPerHour`.

The API also reads these, which the installer doesn't set:

| Setting | Default | |
| --- | --- | --- |
| `SWARMFORGE_SIGNUP_MAX_PER_IP_PER_HOUR` | 10 | per caller address |
| `SWARMFORGE_SIGNUP_MAX_PER_EMAIL_PER_DAY` | 3 | per email address |
| `SWARMFORGE_SIGNUP_MAX_PER_DOMAIN_PER_HOUR` | 20 | per email domain |
| `SWARMFORGE_SIGNUP_RATE_LIMIT_PER_MINUTE` | 5 | per caller address |
| `SWARMFORGE_SIGNUP_POW_MAX_NUMBER` | 200000 | how hard the puzzle is |
| `SWARMFORGE_SIGNUP_POW_MINUTES` | 10 | how long a puzzle is good for |
| `SWARMFORGE_SIGNUP_UNVERIFIED_HOURS` | 24 | when unfinished sign-ups are removed (0: never) |
| `SWARMFORGE_SIGNUP_SWEEP_MINUTES` | 60 | how often that's checked |
| `SWARMFORGE_SIGNUP_CAPTCHA` | (none) | `turnstile` or `recaptcha` |
| `SWARMFORGE_SIGNUP_CAPTCHA_SITE_KEY` | | the widget's public site key |
| `SWARMFORGE_SIGNUP_CAPTCHA_SECRET_PATH` | | a file holding the secret key |

The outside check is on only when all three of its settings are set.

## The API

- `GET /v1/signup` (no sign-in): `open`, the `kinds` offered,
  `terms_url`, `privacy_url`, `terms_version` and `captcha`
  (`{provider, site_key}` when an outside check is on, else null).
  Closed: `open` is false and `kinds` is empty.
- `GET /v1/signup/challenge` (no sign-in): a puzzle, `algorithm`
  (`SHA-256`), `challenge`, `salt`, `signature` and `maxnumber`. The
  answer is the `number` from 0 to `maxnumber` for which
  SHA-256(`salt` followed by the number in decimal) is `challenge`. 404
  while sign-up is closed.
- `POST /v1/signup` (no sign-in): `kind` (`individual` or `org`),
  `email`, `given_name`, `family_name`, `org_name` (for `org`),
  `accept_terms` and `accept_privacy` (both `true`), the
  `terms_version` the page showed, `proof` (the puzzle as it came, plus
  `number`) and `captcha_token` when an outside check is on. Answers 202
  with `{"status": "check_email"}`. 404 when sign-up or that kind is
  closed, 409 for an organization name that's taken, 400 when the terms
  changed or a protection refused it (the puzzle, the outside check, the
  email domain), 422 for a form that isn't complete, 429 when a limit is
  reached, 502 when Zitadel failed.
