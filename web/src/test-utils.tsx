// Shared by the interface tests: a fetch that answers from a table, and
// the app rendered at a path, signed in.
import { QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { AppRoutes, makeQueryClient } from "./App";
import { I18nProvider } from "./lib/i18n";

export type Handler = (url: string, init?: RequestInit) => unknown;

/** Answers fetch from a table of path → JSON (or a Response). */
export function mockApi(routes: Record<string, unknown | Handler>) {
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    const path = url.replace(/^https?:\/\/[^/]+/, "");
    const key = Object.keys(routes).find((k) => path === k || path.split("?")[0] === k);
    if (!key) return new Response(JSON.stringify({ detail: `no mock for ${path}` }), { status: 404 });
    const value = routes[key];
    const result = typeof value === "function" ? (value as Handler)(path, init) : value;
    if (result instanceof Response) return result;
    return new Response(JSON.stringify(result), { status: 200, headers: { "X-Total-Count": "0" } });
  });
}

export function renderAt(path: string) {
  return render(
    <QueryClientProvider client={makeQueryClient()}>
      <I18nProvider lang="en">
        <MemoryRouter initialEntries={[path]}>
          <AppRoutes />
        </MemoryRouter>
      </I18nProvider>
    </QueryClientProvider>,
  );
}

export const CONFIG = { authority: "https://zitadel.example", client_id: "web@sf", scopes: ["openid"] };
export const SIGNED_IN = {
  "/app/config.json": CONFIG,
  "/v1/me/orgs": [{ id: "org-1", name: "Acme", roles: ["admin"], personal: false, home: true }],
  "/v1/me": { user_id: "u1", org_id: "org-1", roles: ["admin"], system_admin: false },
  "/v1/attention": { items: [], dismissed: 0 },
};

