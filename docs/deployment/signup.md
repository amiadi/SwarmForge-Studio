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

## Limits

- Each address may send 5 sign-ups a minute
  (`SWARMFORGE_SIGNUP_RATE_LIMIT_PER_MINUTE`), and the whole server
  takes 30 a minute. There's no CAPTCHA: keep sign-up off on a server
  open to the internet unless you can watch it.
- Accounts whose invitation is never opened stay in Zitadel until
  someone removes them.

## The API

- `GET /v1/signup` (no sign-in): `open`, the `kinds` offered,
  `terms_url`, `privacy_url` and `terms_version`. Closed: `open` is
  false and `kinds` is empty.
- `POST /v1/signup` (no sign-in): `kind` (`individual` or `org`),
  `email`, `given_name`, `family_name`, `org_name` (for `org`),
  `accept_terms` and `accept_privacy` (both `true`) and the
  `terms_version` the page showed. Answers 202 with
  `{"status": "check_email"}`. 404 when sign-up or that kind is closed,
  409 for an organization name that's taken, 400 when the terms changed,
  422 for a form that isn't complete, 429 when the limits are reached,
  502 when Zitadel failed.
