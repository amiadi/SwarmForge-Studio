# SwarmForge web interface

The interface for users and organizations, served by the API at `/app/`
(`app/api/routers/web.py`). What it does and how it's deployed:
[chapter 11 of the manual](../docs/manual/11-web-interface.md).

React 19 + TypeScript + Vite, TanStack Query for the API calls, React
Router, plain CSS (`src/styles.css`). No UI framework and no CDN: the
fonts are bundled, and the build has no inline scripts or styles, so the
API's Content-Security-Policy can stay strict.

```bash
npm ci
npm run typecheck
npm test          # Vitest: lib/, shell/ and page tests
npm run build     # writes dist/, which the api image serves
```

## Layout

| Path | What |
| --- | --- |
| `src/lib/auth.ts` | Sign-in: OpenID Connect code + PKCE against Zitadel, tokens in session storage |
| `src/lib/sha256.ts` | SHA-256 for PKCE where `crypto.subtle` is missing (plain http on a LAN address) |
| `src/lib/api.ts` | `/v1/*` calls with the token and the chosen space (`X-SwarmForge-Org`), and the run event stream |
| `src/lib/session.tsx` | Who's signed in, their spaces and roles in the chosen one |
| `src/lib/i18n.tsx` | Hebrew and English text, and the page direction |
| `src/shell/` | The menu, the space switcher, the user menu, search (Ctrl/⌘ K) |
| `src/pages/` | One file per page |

## Running it against the dev stack

`npm run dev` serves the interface on `http://localhost:5173/app/` and
passes `/v1` and `/app/config.json` to the API:

```bash
SWARMFORGE_API=http://localhost:8000 npm run dev
```

Signing in from the dev server needs `http://localhost:5173/app/callback`
among the login application's redirect URIs in Zitadel (the app
`deploy/ensure_login_app.py` made), and `http://localhost:5173/app/`
among its sign-out URIs. Add them in Zitadel's console, on the
application's page.
