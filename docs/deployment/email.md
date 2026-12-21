# Sending invitation emails

When an admin invites someone (`POST /v1/members`), Zitadel can email
them the invitation. For that Zitadel needs a mail server to send
through. Until one is set up, SwarmForge uses **link mode**: the invite
call returns `invite_link` and the admin passes it on themselves. Link
mode keeps working as the fallback; nothing breaks without email.

Any SMTP server works. A free Gmail account is the simplest to start
with, and every setup path below has a shortcut for it.

## Using a free Gmail account

Gmail does not accept the account's normal password from other
programs. It needs an **app password**: a 16-character code made for
one program, which can be revoked on its own.

1. Turn on **2-Step Verification** for the Google account
   (myaccount.google.com, Security).
2. Open <https://myaccount.google.com/apppasswords>, give the app a
   name (for example "SwarmForge"), and create it. Google shows the
   16-character code once. Keep it for the next step only; don't save it
   in a note, a chat or a file in git.

Google's own notes on app passwords
([support.google.com/mail/answer/185833](https://support.google.com/mail/answer/185833)):

- The option is missing when 2-Step Verification is set up only with
  security keys, for work or school accounts, and with Advanced
  Protection.
- Every app password is revoked when the Google account's password
  changes. Make a new one and run the setup again.

What else to know about sending through Gmail:

- **Server**: `smtp.gmail.com`, port 465 (SSL) or 587 (STARTTLS)
  ([support.google.com/a/answer/176600](https://support.google.com/a/answer/176600)).
  SwarmForge uses 465.
- **Sender**: mail goes out from the Gmail address itself. Another
  "From" address only works if it is set up in Gmail as a "Send mail as"
  address.
- **Limits**: a personal Gmail account is stopped after more than 500
  recipients in one email or more than 500 emails in a day, and can send
  again after 1 to 24 hours
  ([support.google.com/mail/answer/22839](https://support.google.com/mail/answer/22839)).
  That is plenty for invitations in a small team, not for bulk mail.

## Development stack

```bash
./scripts/smtp_setup.sh --gmail you@gmail.com --set-password
```

asks for the app password in the terminal (hidden) and stores it in
`.swarmforge-dev/smtp/password` (mode 0600; `.swarmforge-dev/` is not in
git). Then:

```bash
./scripts/smtp_setup.sh --gmail you@gmail.com --test-to someone@example.com
./scripts/dev_stack_up.sh
```

The first command sets up Zitadel's mail server, sends a test email
(when `--test-to` is given) and activates it only if the test went
through. On Zitadel v4 the test-by-id call answers 501, so it sends
the test through the call that takes the settings (with the provider's
id, Zitadel uses the password it keeps). Only when that answers 501 too
does it say so and activate the provider untested; then invite someone
to check. It needs an instance admin token: it uses `ZITADEL_SEED_PAT`
when set, otherwise it runs `scripts/get_admin_token.sh` (a device login
you approve in the browser). Re-running `dev_stack_up.sh` switches the
API to `SWARMFORGE_MEMBER_INVITES=email`.

For another server instead of Gmail:

```bash
./scripts/smtp_setup.sh --host smtp.example.com:465 --user login \
    --sender noreply@example.com --set-password
./scripts/smtp_setup.sh --host smtp.example.com:465 --user login \
    --sender noreply@example.com
```

`./scripts/smtp_setup.sh --disable` turns email off again (link mode on
the next `dev_stack_up.sh`).

## ./install.sh

The installer asks, as its last question, whether invitations should be
emailed: *no* (link mode, the default), *Gmail* or *another server*.
The password is asked for hidden, or read from `SWARMFORGE_SMTP_PASSWORD`,
and kept in `secrets.json` in the work directory, never in
`answers.json`. On a re-run, Enter keeps the saved password.

The setup is applied after the first organization is created and again
only when the answers or the password change. It uses the short-lived
token Zitadel creates on its first start, which lasts one day; on a later
run, the system admin API's own account (`zitadel_admin_api_token` in
`secrets.json`, instance role IAM_OWNER). `ZITADEL_SEED_PAT`, when set,
comes first; it's needed only by an install that has neither. If the
setup fails, the installer says why, keeps link mode and the rest of the
install stands, but it ends with a "Not finished" list and exit code 5.

Answers file keys (`email`):

| Key | Values |
| --- | --- |
| `mode` | `none` (default), `gmail`, `smtp` |
| `address` | the Gmail address (`gmail`) |
| `host`, `user`, `sender` | `host:port`, login and From address (`smtp`) |
| `sender_name`, `reply_to` | optional; sender name defaults to "SwarmForge Studio" |
| `test_to` | optional address for a test email before activating |

## Helm without the installer

Add the password to the chart's Secret (`secrets.existingSecret`) as
`smtp-password`, and an instance admin token as `zitadel-admin-token`.
Then set:

```yaml
email:
  configure: true
  gmail: you@gmail.com          # or host/user/sender for another server
  testTo: someone@example.com   # optional
```

A hook Job (`email-setup`) sets up the mail server after each install or
upgrade, and the API switches to email mode. `api.memberInvites` sets
the mode by hand.

## How it works

`deploy/ensure_smtp.py` uses Zitadel's admin API. It finds the provider
it made before (by its description, "SwarmForge SMTP") or adds one,
optionally sends a test email, and activates it. It is safe to run again
and never prints the password. Zitadel refuses a sender address outside
the instance's domains when its domain policy requires that; the script
checks that first and says so.

The invitation email links to Zitadel's own invite page, on the address
the API reaches Zitadel by (its issuer). With `./install.sh` and Helm
that is already the public auth host. The dev stack's issuer is
`localhost`, so `dev_stack_up.sh` sets `SWARMFORGE_ZITADEL_PUBLIC_URL`
to the first address it was given (`./scripts/dev_stack_up.sh
192.168.1.50` gives `http://192.168.1.50:8081`), or to
`SWARMFORGE_PUBLIC_HOST` when that is set, and invitation links open
there. `SWARMFORGE_ZITADEL_INVITE_URL` points the link at another page
altogether. The email's wording is edited in Zitadel's console (Default
settings, Message texts).
