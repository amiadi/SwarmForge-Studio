# Logging a person into SwarmForge Studio: a template

`/admin/deployment`'s "Log in" button is a real, working OIDC client —
not a mock — and this doc is about reusing it as a starting point for
your own client, not about the admin page itself.

## What it is

- A public OIDC app (no client secret) registered in this deployment's
  Zitadel instance by [`deploy/ensure_login_app.py`](../../deploy/ensure_login_app.py).
  Re-running that script is safe (it updates the existing app rather than
  duplicating it) and is how you add your own client's redirect URI to it,
  or register a separate app the same way for a client of your own.
- Authorization Code + PKCE (`S256`), the standard flow for anything that
  runs in a browser and can't keep a secret.
- The whole token exchange happens in the browser, straight from
  `app/api/routers/deployment.py`'s page to Zitadel — no backend
  endpoint of this project's own API is involved in login itself. Your
  client doesn't need one either.

## The flow, in short

1. Generate a random `code_verifier`, derive `code_challenge =
   base64url(sha256(code_verifier))`, and a random `state`. Keep
   `code_verifier` and `state` around until step 3 (e.g.
   `sessionStorage`).
2. Redirect the browser to:

   ```
   {issuer}/oauth/v2/authorize
     ?client_id={your_client_id}
     &response_type=code
     &redirect_uri={your_callback_url}
     &scope=openid profile email
            urn:zitadel:iam:org:project:role:admin
            urn:zitadel:iam:org:project:role:editor
            urn:zitadel:iam:org:project:role:viewer
            urn:zitadel:iam:org:project:role:system_admin
            urn:zitadel:iam:user:resourceowner
            urn:zitadel:iam:org:project:id:zitadel:aud
     &code_challenge={code_challenge}
     &code_challenge_method=S256
     &state={state}
   ```

   `{issuer}` is this deployment's Zitadel: same host as your page,
   port `8081` (see `README.md` on this project's multi-address setup —
   derive it from `location.hostname` rather than hardcoding one host).

3. Zitadel redirects back to `redirect_uri` with `?code=...&state=...`.
   Check `state` matches what you saved, then exchange the code:

   ```
   POST {issuer}/oauth/v2/token
   Content-Type: application/x-www-form-urlencoded

   grant_type=authorization_code
   &code={code}
   &redirect_uri={your_callback_url}
   &client_id={your_client_id}
   &code_verifier={code_verifier}
   ```

   The response's `access_token` is a bearer token — send it as
   `Authorization: Bearer {access_token}` to any of this API's endpoints
   that need a role (see `app/api/auth.py`).

See `app/api/routers/deployment.py`'s `<script>` (functions `login`,
`handleCallback`, `sha256`) for a complete, working implementation,
including a pure-JS SHA-256 fallback for browsers that load the page
over plain `http` from a non-localhost address, where `crypto.subtle`
is unavailable (a "secure context" restriction — see that file's
comment above `sha256Pure`).

## The scopes that matter

- `urn:zitadel:iam:org:project:role:<role>`, once for each role, and
  `urn:zitadel:iam:user:resourceowner` — without them, the access
  token has no role/org claims and every call gets `403 "requires at
  least '<role>' role, has frozenset()"` from `app/api/auth.py`. Ask
  for each role by name: the project doesn't assert roles by itself
  (its "assert roles on authentication" setting is off), so the
  generic `urn:zitadel:iam:org:project:roles` scope gets no roles.
  Ask for `system_admin` only if your app needs to know who is a
  system administrator of the deployment.
- `urn:zitadel:iam:org:project:id:zitadel:aud` — adds Zitadel's own
  management API to the token's audience; only needed if your client
  also calls Zitadel's own APIs directly (this project's own API
  doesn't require it, but it's harmless to include).

## Registering your own client

```
ZITADEL_SEED_PAT=<a PAT or admin access token> python -m deploy.ensure_login_app \
    --app-name "My Own Client" \
    --redirect-host localhost --redirect-host my-host.example
```

This creates (or updates) an OIDC app under the same project as the
admin page's own login app, with `accessTokenType: JWT` and role
assertion turned on (both required — see that script's comments for
why) and prints the `client_id` to use in step 2 above. It is not a
secret: unlike a PAT or this deployment's Zitadel system key, a
`client_id` is visible in the redirect URL of any login, so it's fine
to put in a config file or commit.
