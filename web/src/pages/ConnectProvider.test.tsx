// The guided "connect a sign-in provider" panel (ConnectProvider.tsx,
// idpGuides.ts) and the real test sign-in, against a mocked API.
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import type { OrgIdentity } from "../lib/types";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";
import { browser } from "./ConnectProvider";
import { entraProblems, entraScript, failureHint, parseEntraOutput, toRequest } from "./idpGuides";

const TENANT = "8f2e1c4a-1b2c-4d5e-8f90-123456789abc";
const APP = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d";

const ENTRA = {
  id: "idp-7",
  name: "Microsoft",
  kind: "oidc",
  state: "active",
  on_login_page: true,
  auto_create_users: true,
  details: { issuer: `https://login.microsoftonline.com/${TENANT}/v2.0`, client_id: APP, preset: "entra" },
};

const IDENTITY: OrgIdentity = {
  configured: true,
  org: { id: "3125", name: "Acme", primary_domain: "acme.auth.example" },
  login: { password_login: true, external_login: true, mfa_required: false, own_settings: true },
  providers: [],
  shared_providers: [],
  sign_in_scope: "urn:zitadel:iam:org:id:3125",
};

const body = (init?: RequestInit) => JSON.parse(String(init?.body));

beforeEach(() => {
  resetConfigForTests();
  sessionStorage.setItem("sf.tokens", JSON.stringify({ access_token: "tok", expires_at: Date.now() + 600_000 }));
});

afterEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("guides", () => {
  it("reads the Entra script's output", () => {
    const out = `WARNING: The output includes credentials that you must protect.\n{\n  "appId": "${APP}",\n  "password": "abc~DEF.123",\n  "tenant": "${TENANT.toUpperCase()}"\n}`;
    expect(parseEntraOutput(out)).toEqual({ tenant_id: TENANT, client_id: APP, client_secret: "abc~DEF.123" });
    expect(parseEntraOutput("nothing here")).toBeNull();
  });

  it("writes a script with this installation's redirect address, safely quoted", () => {
    const script = entraScript("Acme's SwarmForge", "https://auth.acme.example/idps/callback");
    expect(script).toContain("REDIRECT='https://auth.acme.example/idps/callback'");
    expect(script).toContain(`APP_NAME='Acme'\\''s SwarmForge'`);
    expect(script).toContain("--sign-in-audience AzureADMyOrg");
    expect(script).toContain('"name":"email"');
    expect(script).toContain("az ad app credential reset");
  });

  it("names the usual Entra ID mix-ups", () => {
    expect(entraProblems({ tenant_id: TENANT, client_id: TENANT, client_secret: "x" }).map(([k]) => k)).toEqual(["client_id"]);
    expect(entraProblems({ tenant_id: "acme.com", client_id: APP, client_secret: APP }).map(([k]) => k)).toEqual(["tenant_id", "client_secret"]);
    expect(entraProblems({ tenant_id: TENANT, client_id: APP, client_secret: "abc~DEF" })).toEqual([]);
  });

  it("builds each provider's issuer from the few values asked", () => {
    expect(toRequest("keycloak", { name: "KC", server: "https://sso.acme.com/", realm: "acme", client_id: "sf", client_secret: "s" }).body.issuer).toBe(
      "https://sso.acme.com/realms/acme",
    );
    expect(toRequest("okta", { name: "Okta", domain: "https://acme-admin.okta.com/", client_id: "c", client_secret: "s" }).body.issuer).toBe(
      "https://acme.okta.com",
    );
    expect(toRequest("google", { name: "G", client_id: "c", client_secret: "s" }).body.issuer).toBe("https://accounts.google.com");
    expect(toRequest("adfs", { name: "AD FS", host: "adfs.acme.com" }).body).toMatchObject({
      metadata_url: "https://adfs.acme.com/FederationMetadata/2007-06/FederationMetadata.xml",
      name_id_format: "persistent",
    });
  });

  it("explains Entra's error codes", () => {
    expect(failureHint("AADSTS50011: The redirect URI ... does not match")?.[1]).toMatch(/redirect address/);
    expect(failureHint("invalid_client: AADSTS7000215 Invalid client secret provided")?.[1]).toMatch(/Secret ID/);
    expect(failureHint("the sign-in service couldn't store one of this person's attributes (it holds bytes, such as objectGUID)")?.[1]).toMatch(/sAMAccountName as the id/);
    expect(failureHint("something else")).toBeNull();
  });
});

describe("cards", () => {
  it("show each provider's logo", async () => {
    mockApi({ ...SIGNED_IN, "/v1/org/identity": IDENTITY });
    renderAt("/sign-in");
    const google = await screen.findByRole("button", { name: /^Google Workspace/ });
    expect(google.querySelector(".lg.logo img")?.getAttribute("src")).toMatch(/google/);
    const entra = screen.getByRole("button", { name: /^Microsoft Entra ID/ });
    expect(entra.querySelector(".lg.logo img")?.getAttribute("src")).toMatch(/entra/);
  });
});

describe("connecting Entra ID", () => {
  it("fills in from the script's output, refuses the tenant as client id, and connects", async () => {
    const added = vi.fn();
    mockApi({
      ...SIGNED_IN,
      "/v1/org/identity": IDENTITY,
      "/v1/org/identity/providers/oidc": (_p: string, init?: RequestInit) => {
        added(body(init));
        return ENTRA;
      },
      "/v1/org/identity/providers/idp-7/sign-in-test": { ok: true, reason: null, auth_url: "https://login.microsoftonline.com/x/authorize?y=1", form_url: null, form_fields: null },
    });
    const went = vi.spyOn(browser, "assign").mockImplementation(() => {});
    renderAt("/sign-in");
    await userEvent.click(await screen.findByRole("button", { name: /^Microsoft Entra ID/ }));
    expect(screen.getByRole("dialog", { name: "Connect Microsoft Entra ID" })).toBeInTheDocument();
    // The redirect address of this installation is in the script.
    expect(screen.getByText(/REDIRECT='https:\/\/zitadel\.example\/idps\/callback'/)).toBeInTheDocument();

    // The tenant pasted as the client id is named, and Connect waits.
    await userEvent.type(screen.getByLabelText("Directory (tenant) ID"), TENANT);
    await userEvent.type(screen.getByLabelText("Application (client) ID"), TENANT);
    expect(screen.getByText(/That's the tenant ID/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Connect" })).toBeDisabled();

    await userEvent.click(screen.getByLabelText("Paste what the script printed"));
    await userEvent.paste(`{"appId": "${APP}", "password": "abc~DEF.123", "tenant": "${TENANT}"}`);
    expect(screen.getByText("Filled in from the script's output.")).toBeInTheDocument();
    expect(screen.getByLabelText("Application (client) ID")).toHaveValue(APP);
    await userEvent.click(screen.getByRole("button", { name: "Connect" }));
    await waitFor(() => expect(added).toHaveBeenCalled());
    expect(added.mock.calls[0][0]).toEqual({
      name: "Microsoft",
      issuer: `https://login.microsoftonline.com/${TENANT}/v2.0`,
      client_id: APP,
      client_secret: "abc~DEF.123",
      scopes: ["openid", "profile", "email"],
      id_token_mapping: true,
      auto_create_users: true,
    });

    // Then a real test sign-in: off to the provider.
    expect(await screen.findByText(/Microsoft is connected/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try signing in" }));
    await waitFor(() => expect(went).toHaveBeenCalledWith("https://login.microsoftonline.com/x/authorize?y=1"));
  });
});

describe("back from a test sign-in", () => {
  it("shows what the provider sent", async () => {
    const read = vi.fn();
    mockApi({
      ...SIGNED_IN,
      "/v1/org/identity": { ...IDENTITY, providers: [ENTRA] },
      "/v1/org/identity/providers/idp-7/sign-in-test/result": (_p: string, init?: RequestInit) => {
        read(body(init));
        return { ok: true, reason: null, username: "dana@acme.example", email: null, display_name: "Dana", existing_user: false, missing: ["email"] };
      },
    });
    renderAt("/sign-in?idp_test=idp-7&id=intent-1&token=tok-1");
    expect(await screen.findByText("Sign-in through Microsoft works")).toBeInTheDocument();
    expect(read).toHaveBeenCalledWith({ intent_id: "intent-1", token: "tok-1" });
    expect(screen.getByText(/The provider sent: Dana \(-\)/)).toBeInTheDocument();
    expect(screen.getByText(/sent no email address/)).toBeInTheDocument();
  });

  it("explains a failure from the provider", async () => {
    mockApi({ ...SIGNED_IN, "/v1/org/identity": { ...IDENTITY, providers: [ENTRA] } });
    renderAt("/sign-in?idp_test=idp-7&id=intent-1&error=access_denied&error_description=AADSTS50011%3A+redirect+URI+mismatch");
    expect(await screen.findByText("Sign-in through Microsoft didn't work")).toBeInTheDocument();
    expect(screen.getByText(/AADSTS50011/)).toBeInTheDocument();
    expect(screen.getByText(/The redirect address isn't registered/)).toBeInTheDocument();
  });
});
