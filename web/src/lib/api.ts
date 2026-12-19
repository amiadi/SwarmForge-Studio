// Calls to the API (/v1/*), with the signed-in user's token and the
// space they picked in the org switcher (X-SwarmForge-Org,
// app/api/auth.py). A 401 sends the browser back through sign-in.
import { clearTokens, getTokens } from "./auth";

export const SPACE_KEY = "sf.space";
export const PERSONAL = "personal";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
  ) {
    super(detail || `HTTP ${status}`);
  }
}

type Listener = () => void;
let onSignedOut: Listener = () => {};

/** What to do when the API says the token is no good (App wires it). */
export function setSignedOutHandler(listener: Listener): void {
  onSignedOut = listener;
}

export function currentSpace(): string | null {
  return localStorage.getItem(SPACE_KEY);
}

export function setCurrentSpace(id: string | null): void {
  if (id) localStorage.setItem(SPACE_KEY, id);
  else localStorage.removeItem(SPACE_KEY);
}

export function authHeaders(extra?: HeadersInit): Headers {
  const headers = new Headers(extra);
  const tokens = getTokens();
  if (tokens) headers.set("Authorization", `Bearer ${tokens.access_token}`);
  const space = currentSpace();
  if (space) headers.set("X-SwarmForge-Org", space);
  return headers;
}

export interface RequestOptions {
  method?: string;
  body?: unknown;
  headers?: HeadersInit;
  signal?: AbortSignal;
}

export interface ApiResponse<T> {
  data: T;
  headers: Headers;
}

export async function apiFull<T>(path: string, options: RequestOptions = {}): Promise<ApiResponse<T>> {
  if (!getTokens()) {
    onSignedOut();
    throw new ApiError(401, "signed out");
  }
  const headers = authHeaders(options.headers);
  let body: BodyInit | undefined;
  if (options.body !== undefined) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(options.body);
  }
  const response = await fetch(path, {
    method: options.method ?? (body ? "POST" : "GET"),
    headers,
    body,
    signal: options.signal,
  });
  if (response.status === 401) {
    clearTokens();
    onSignedOut();
    throw new ApiError(401, await detailOf(response));
  }
  if (!response.ok) throw new ApiError(response.status, await detailOf(response));
  const data = (response.status === 204 ? undefined : await response.json()) as T;
  return { data, headers: response.headers };
}

export async function api<T>(path: string, options: RequestOptions = {}): Promise<T> {
  return (await apiFull<T>(path, options)).data;
}

/** A call that needs no sign-in (sign-up): no token, and a 401 doesn't
 * sign anyone out. */
export async function publicApi<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const headers = new Headers(options.headers);
  let body: BodyInit | undefined;
  if (options.body !== undefined) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(options.body);
  }
  const response = await fetch(path, {
    method: options.method ?? (body ? "POST" : "GET"),
    headers,
    body,
    signal: options.signal,
  });
  if (!response.ok) throw new ApiError(response.status, await detailOf(response));
  return (await response.json()) as T;
}

async function detailOf(response: Response): Promise<string> {
  try {
    const body = await response.json();
    const detail = body?.detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      // FastAPI's validation errors: field and message.
      return detail
        .map((d: { loc?: unknown[]; msg?: string }) =>
          [d.loc?.slice(1).join("."), d.msg].filter(Boolean).join(": "),
        )
        .join("; ");
    }
    return JSON.stringify(body);
  } catch {
    return response.statusText;
  }
}

export interface SseMessage {
  id?: string;
  event: string;
  data: string;
}

/** Splits a text/event-stream body into messages. Exported for tests. */
export function parseSse(buffer: string): { messages: SseMessage[]; rest: string } {
  const messages: SseMessage[] = [];
  const normalized = buffer.replace(/\r\n/g, "\n");
  const blocks = normalized.split("\n\n");
  const rest = blocks.pop() ?? "";
  for (const block of blocks) {
    let event = "message";
    let id: string | undefined;
    const data: string[] = [];
    for (const line of block.split("\n")) {
      if (!line || line.startsWith(":")) continue;
      const colon = line.indexOf(":");
      const field = colon < 0 ? line : line.slice(0, colon);
      const value = colon < 0 ? "" : line.slice(colon + 1).replace(/^ /, "");
      if (field === "event") event = value;
      else if (field === "data") data.push(value);
      else if (field === "id") id = value;
    }
    if (data.length) messages.push({ id, event, data: data.join("\n") });
  }
  return { messages, rest };
}

/**
 * Reads a server-sent event stream with the user's token. EventSource
 * can't send an Authorization header, so this uses fetch. Resolves when
 * the stream ends (the server closes it once the run has finished).
 */
export async function streamEvents(
  path: string,
  onMessage: (message: SseMessage) => void,
  signal: AbortSignal,
): Promise<void> {
  const response = await fetch(path, {
    headers: authHeaders({ Accept: "text/event-stream" }),
    signal,
  });
  if (response.status === 401) {
    clearTokens();
    onSignedOut();
    throw new ApiError(401, "signed out");
  }
  if (!response.ok || !response.body) {
    throw new ApiError(response.status, await detailOf(response));
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    const { messages, rest } = parseSse(buffer);
    buffer = rest;
    messages.forEach(onMessage);
  }
}
