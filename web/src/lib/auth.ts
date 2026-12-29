// Signing in: OpenID Connect authorization code + PKCE against the
// stack's Zitadel, as a public client ("SwarmForge Web", set up by the
// installer: deploy/ensure_system_access.py --web-url). The API tells
// us where Zitadel is and which client to use (GET /app/config.json).
//
// Tokens live in sessionStorage: gone when the tab closes, never in a
// cookie the API would have to guard against CSRF. There's no refresh
// token: when the access token runs out (or the API answers 401) the
// browser goes back through Zitadel, which signs the user straight back
// in while its own session lasts.
import { b64url, sha256 } from "./sha256";

export interface WebConfig {
  authority: string;
  client_id: string;
  scopes: string[];
  error?: string | null;
  // The longest agent turn a swarm may allow. Older servers leave it out.
  max_turn_timeout_seconds?: number;
}

export interface Tokens {
  access_token: string;
  id_token?: string;
  expires_at: number; // ms since epoch
}

export interface IdClaims {
  sub?: string;
  name?: string;
  given_name?: string;
  email?: string;
  preferred_username?: string;
}

const TOKENS = "sf.tokens";
const VERIFIER = "sf.pkce.verifier";
const STATE = "sf.pkce.state";
const RETURN_TO = "sf.return_to";
const ORG = "sf.org";
const ORG_ID = /^[A-Za-z0-9_-]{1,64}$/;
const BASE = import.meta.env.BASE_URL; // "/app/"

let configPromise: Promise<WebConfig> | null = null;

export function loadConfig(fetchImpl: typeof fetch = fetch): Promise<WebConfig> {
  configPromise ??= fetchImpl(`${BASE}config.json`, { cache: "no-store" }).then(async (r) => {
    if (!r.ok) throw new Error(`config.json: ${r.status}`);
    return (await r.json()) as WebConfig;
  });
  return configPromise;
}

export function resetConfigForTests(): void {
  configPromise = null;
}

export function callbackUri(): string {
  return `${location.origin}${BASE}callback`;
}

export function homeUri(): string {
  return `${location.origin}${BASE}`;
}

function randomString(bytes: number): string {
  return b64url(crypto.getRandomValues(new Uint8Array(bytes)));
}

export function getTokens(now = Date.now()): Tokens | null {
  const raw = sessionStorage.getItem(TOKENS);
  if (!raw) return null;
  try {
    const tokens = JSON.parse(raw) as Tokens;
    // A minute's margin, so a request doesn't leave with a token that
    // runs out on the way.
    if (!tokens.access_token || tokens.expires_at - 60_000 <= now) return null;
    return tokens;
  } catch {
    return null;
  }
}

export function clearTokens(): void {
  sessionStorage.removeItem(TOKENS);
}

export function decodeJwt<T = Record<string, unknown>>(token: string | undefined): T | null {
  if (!token) return null;
  const part = token.split(".")[1];
  if (!part) return null;
  try {
    const padded = part.replace(/-/g, "+").replace(/_/g, "/");
    const bin = atob(padded + "===".slice((padded.length + 3) % 4));
    const bytes = Uint8Array.from(bin, (c) => c.charCodeAt(0));
    return JSON.parse(new TextDecoder().decode(bytes)) as T;
  } catch {
    return null;
  }
}

export function idClaims(): IdClaims {
  const tokens = getTokens();
  return decodeJwt<IdClaims>(tokens?.id_token) ?? decodeJwt<IdClaims>(tokens?.access_token) ?? {};
}

// Signing in "as an organization": a link like /app/?org=<id> (an org
// admin shares it from the Sign-in page) opens that organization's own
// login page in Zitadel, with its own directory or provider and its own
// rules. The choice is remembered in this browser; /app/?org= forgets it.

/** Reads ?org= from the address and remembers (or forgets) it. */
export function rememberOrgFrom(search: string): void {
  const params = new URLSearchParams(search);
  if (!params.has("org")) return;
  const id = params.get("org") ?? "";
  if (ORG_ID.test(id)) localStorage.setItem(ORG, id);
  else localStorage.removeItem(ORG);
}

/** The organization this browser signs in as, if any. */
export function signInOrg(): string | null {
  const id = localStorage.getItem(ORG);
  return id && ORG_ID.test(id) ? id : null;
}

export function forgetSignInOrg(): void {
  localStorage.removeItem(ORG);
}

/** The OIDC scope that opens an organization's own login page. */
export function orgScope(id: string): string {
  return `urn:zitadel:iam:org:id:${id}`;
}

/** The link an org admin shares: signs in through their org's page. */
export function orgSignInLink(id: string): string {
  return `${homeUri()}?org=${encodeURIComponent(id)}`;
}

function withoutOrgParam(path: string): string {
  const [pathname, query = ""] = path.split("?", 2);
  const params = new URLSearchParams(query);
  params.delete("org");
  const rest = params.toString();
  return rest ? `${pathname}?${rest}` : pathname;
}

/** Sends the browser to Zitadel's sign-in; comes back to /app/callback. */
export async function signIn(config: WebConfig, returnTo?: string): Promise<void> {
  const verifier = randomString(32);
  const state = randomString(16);
  sessionStorage.setItem(VERIFIER, verifier);
  sessionStorage.setItem(STATE, state);
  sessionStorage.setItem(RETURN_TO, safeReturn(withoutOrgParam(returnTo ?? location.pathname + location.search)));
  const org = signInOrg();
  const challenge = b64url(await sha256(verifier));
  const params = new URLSearchParams({
    client_id: config.client_id,
    response_type: "code",
    redirect_uri: callbackUri(),
    scope: [...config.scopes, ...(org ? [orgScope(org)] : [])].join(" "),
    code_challenge: challenge,
    code_challenge_method: "S256",
    state,
  });
  location.assign(`${config.authority}/oauth/v2/authorize?${params}`);
}

/** Only a path inside the interface: never another site. */
export function safeReturn(path: string | null | undefined): string {
  if (!path || !path.startsWith(BASE) || path.startsWith("//") || path.includes("\\")) {
    return BASE;
  }
  if (path.startsWith(`${BASE}callback`)) return BASE;
  return path;
}

export class SignInError extends Error {}

/** Finishes the sign-in on /app/callback. Returns where to go next. */
export async function finishSignIn(
  config: WebConfig,
  search: string,
  fetchImpl: typeof fetch = fetch,
): Promise<string> {
  const params = new URLSearchParams(search);
  const error = params.get("error");
  if (error) throw new SignInError(params.get("error_description") || error);
  const code = params.get("code");
  const state = params.get("state");
  const expected = sessionStorage.getItem(STATE);
  const verifier = sessionStorage.getItem(VERIFIER);
  const returnTo = safeReturn(sessionStorage.getItem(RETURN_TO));
  sessionStorage.removeItem(STATE);
  sessionStorage.removeItem(VERIFIER);
  sessionStorage.removeItem(RETURN_TO);
  if (!code || !verifier || !state || state !== expected) {
    throw new SignInError("state");
  }
  const response = await fetchImpl(`${config.authority}/oauth/v2/token`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "authorization_code",
      code,
      redirect_uri: callbackUri(),
      client_id: config.client_id,
      code_verifier: verifier,
    }),
  });
  if (!response.ok) throw new SignInError(`token ${response.status}`);
  const body = (await response.json()) as {
    access_token: string;
    id_token?: string;
    expires_in?: number;
  };
  const tokens: Tokens = {
    access_token: body.access_token,
    id_token: body.id_token,
    expires_at: Date.now() + (body.expires_in ?? 3600) * 1000,
  };
  sessionStorage.setItem(TOKENS, JSON.stringify(tokens));
  return returnTo;
}

/** Ends the Zitadel session too, then comes back to /app/. */
export async function signOut(config: WebConfig): Promise<void> {
  const idToken = getTokens(0)?.id_token ?? readRaw()?.id_token;
  clearTokens();
  const params = new URLSearchParams({
    client_id: config.client_id,
    post_logout_redirect_uri: homeUri(),
  });
  if (idToken) params.set("id_token_hint", idToken);
  location.assign(`${config.authority}/oidc/v1/end_session?${params}`);
}

function readRaw(): Tokens | null {
  try {
    return JSON.parse(sessionStorage.getItem(TOKENS) ?? "null") as Tokens | null;
  } catch {
    return null;
  }
}
