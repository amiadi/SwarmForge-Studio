// The Sign-in page (an organization's own directory and providers) and
// giving a role to people the directory created, against a mocked API.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import type { OrgIdentity } from "../lib/types";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";
import { EMPTY_LDAP, EMPTY_OIDC, EMPTY_SAML, toLdapBody, toOidcBody, toSamlBody } from "./OrgSignIn";

const AD = {
  id: "idp-1",
  name: "Acme AD",
  kind: "ldap",
  state: "active",
  on_login_page: true,
  auto_create_users: true,
  details: { servers: ["ldaps://dc1.acme.example:636"], base_dn: "DC=acme,DC=example" },
};

const IDENTITY: OrgIdentity = {
  configured: true,
  org: { id: "3125", name: "Acme", primary_domain: "acme.auth.example" },
  login: { password_login: true, external_login: true, mfa_required: false, own_settings: true },
  providers: [AD],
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

describe("form helpers", () => {
  it("sends servers and filters as lists and no empty CA", () => {
    const sent = toLdapBody({
      ...EMPTY_LDAP,
      name: " AD ",
      servers: "ldaps://a:636\n\nldaps://b:636",
      user_filters: "sAMAccountName, userPrincipalName",
    });
    expect(sent.name).toBe("AD");
    expect(sent.servers).toEqual(["ldaps://a:636", "ldaps://b:636"]);
    expect(sent.user_filters).toEqual(["sAMAccountName", "userPrincipalName"]);
    expect(sent.root_ca_pem).toBeNull();
    expect(toOidcBody({ ...EMPTY_OIDC, scopes: "openid  profile,email" }).scopes).toEqual(["openid", "profile", "email"]);
  });

  it("sends only the SAML metadata source that was picked", () => {
    const byUrl = toSamlBody({ ...EMPTY_SAML, name: " ADFS ", metadata_url: " https://adfs/md ", metadata_xml: "<x/>" });
    expect(byUrl).toMatchObject({ name: "ADFS", metadata_url: "https://adfs/md", binding: "redirect", name_id_format: "persistent" });
    expect(byUrl).not.toHaveProperty("metadata_xml");
    expect(byUrl).not.toHaveProperty("transient_mapping_attribute");
    const byXml = toSamlBody({ ...EMPTY_SAML, source: "xml", metadata_xml: "<md/>", name_id_format: "transient", transient_mapping_attribute: " uid " });
    expect(byXml).toMatchObject({ metadata_xml: "<md/>", transient_mapping_attribute: "uid" });
    expect(byXml).not.toHaveProperty("metadata_url");
  });
});

describe("sign-in page", () => {
  it("shows the organization's sign-in link and its directory", async () => {
    mockApi({ ...SIGNED_IN, "/v1/org/identity": IDENTITY });
    renderAt("/sign-in");
    expect(await screen.findByText("Acme AD")).toBeInTheDocument();
    expect(screen.getByText(/\/app\/\?org=3125$/)).toBeInTheDocument();
    expect(screen.getByText("ldaps://dc1.acme.example:636 · DC=acme,DC=example")).toBeInTheDocument();
  });

  it("warns about a directory whose id holds bytes", async () => {
    const OLD = { ...AD, details: { ...AD.details, id_attribute: "objectGUID", id_attribute_binary: true } };
    mockApi({ ...SIGNED_IN, "/v1/org/identity": { ...IDENTITY, providers: [OLD] } });
    renderAt("/sign-in");
    expect(await screen.findByText(/This directory's id is objectGUID/)).toBeInTheDocument();
  });

  it("uses a text id attribute for a new directory", () => {
    expect(toLdapBody({ ...EMPTY_LDAP, name: "AD", servers: "ldaps://a:636" }).id_attribute).toBe("sAMAccountName");
  });

  it("says when an OIDC provider inside the network isn't allowed yet", async () => {
    const KC = { ...AD, id: "idp-2", name: "Acme Keycloak", kind: "oidc", details: { issuer: "https://sso.acme.example/realms/acme" } };
    mockApi({
      ...SIGNED_IN,
      "/v1/org/identity": { ...IDENTITY, providers: [KC] },
      "/v1/org/identity/providers/idp-2/test": {
        ok: false,
        reason: "Discovery has failed: dial tcp 10.20.0.15:443: address is denied by '10.0.0.0/8'",
        sign_in_host: null,
      },
    });
    renderAt("/sign-in");
    await userEvent.click(await screen.findByRole("button", { name: "Quick check" }));
    expect(await screen.findByText(/org_sign_in\.internal_networks/)).toBeInTheDocument();
  });

  it("shows what to register at a SAML provider", async () => {
    const SAML = {
      ...AD,
      id: "idp-3",
      name: "Uni SAML",
      kind: "saml",
      details: {
        idp_entity_id: "https://idp.uni.example/idp/shibboleth",
        sp_entity_id: "https://auth.example/idps/idp-3/saml/metadata",
        sp_acs_url: "https://auth.example/idps/idp-3/saml/acs",
      },
    };
    mockApi({ ...SIGNED_IN, "/v1/org/identity": { ...IDENTITY, providers: [SAML] } });
    renderAt("/sign-in");
    expect(await screen.findByText("Uni SAML")).toBeInTheDocument();
    expect(within(screen.getByText("Uni SAML").closest("li")!).getByText("SAML")).toBeInTheDocument();
    expect(screen.getByText("https://idp.uni.example/idp/shibboleth")).toBeInTheDocument();
    expect(screen.getByText("https://auth.example/idps/idp-3/saml/metadata")).toBeInTheDocument();
    expect(screen.getByText("https://auth.example/idps/idp-3/saml/acs")).toBeInTheDocument();
  });

  it("connects a SAML provider from its metadata address, then shows what to register", async () => {
    const added = vi.fn();
    mockApi({
      ...SIGNED_IN,
      "/v1/org/identity": { ...IDENTITY, providers: [] },
      "/v1/org/identity/providers/saml": (_p: string, init?: RequestInit) => {
        added(body(init));
        return {
          ...AD,
          name: "ADFS",
          kind: "saml",
          details: { sp_entity_id: "https://auth.example/idps/9/saml/metadata", sp_acs_url: "https://auth.example/idps/9/saml/acs" },
        };
      },
    });
    renderAt("/sign-in");
    await userEvent.click(await screen.findByRole("button", { name: /^SAML 2\.0/ }));
    await userEvent.type(screen.getByLabelText("Name"), "ADFS");
    await userEvent.type(screen.getByLabelText("Metadata address"), "https://adfs.acme.example/md.xml");
    await userEvent.selectOptions(screen.getByLabelText("Binding"), "post");
    await userEvent.click(screen.getByRole("button", { name: "Add" }));
    await waitFor(() => expect(added).toHaveBeenCalled());
    expect(added.mock.calls[0][0]).toEqual({
      name: "ADFS",
      metadata_url: "https://adfs.acme.example/md.xml",
      binding: "post",
      signed_requests: false,
      name_id_format: "persistent",
      auto_create_users: true,
    });
    expect(await screen.findByText("https://auth.example/idps/9/saml/acs")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try signing in" })).toBeInTheDocument();
  });

  it("says when a SAML metadata address inside the network isn't allowed yet", async () => {
    mockApi({
      ...SIGNED_IN,
      "/v1/org/identity": { ...IDENTITY, providers: [] },
      "/v1/org/identity/providers/saml": () =>
        new Response(
          JSON.stringify({ detail: "Zitadel: Get \"https://10.20.0.15/md\": dial tcp 10.20.0.15:443: address is denied by '10.0.0.0/8'" }),
          { status: 502 },
        ),
    });
    renderAt("/sign-in");
    await userEvent.click(await screen.findByRole("button", { name: /^SAML 2\.0/ }));
    await userEvent.type(screen.getByLabelText("Name"), "ADFS");
    await userEvent.type(screen.getByLabelText("Metadata address"), "https://10.20.0.15/md");
    await userEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByText(/org_sign_in\.internal_networks/)).toBeInTheDocument();
  });

  it("tests the directory with a person's user name and password", async () => {
    const tested = vi.fn();
    mockApi({
      ...SIGNED_IN,
      "/v1/org/identity": IDENTITY,
      "/v1/org/identity/providers/idp-1/test": (_p: string, init?: RequestInit) => {
        tested(body(init));
        return { ok: true, reason: null, username: "alice", email: "alice@acme.example", display_name: "Alice", existing_user: false };
      },
    });
    renderAt("/sign-in");
    await userEvent.click(await screen.findByRole("button", { name: "Test" }));
    await userEvent.type(screen.getByLabelText("User name in the directory"), "alice");
    await userEvent.type(screen.getByLabelText("Their password"), "pw");
    await userEvent.click(screen.getByRole("button", { name: "Run test" }));
    expect(await screen.findByText(/Works: Alice \(alice@acme.example\)/)).toBeInTheDocument();
    expect(tested).toHaveBeenCalledWith({ username: "alice", password: "pw" });
    // The password doesn't stay in the form.
    expect(screen.getByLabelText("Their password")).toHaveValue("");
  });

  it("connects an Active Directory from its domain name", async () => {
    const added = vi.fn();
    mockApi({
      ...SIGNED_IN,
      "/v1/org/identity": { ...IDENTITY, providers: [] },
      "/v1/org/identity/providers/ldap": (_p: string, init?: RequestInit) => {
        added(body(init));
        return AD;
      },
    });
    renderAt("/sign-in");
    expect(await screen.findByText(/No directory or provider yet/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /^Active Directory/ }));
    const dialog = screen.getByRole("dialog", { name: "Connect Active Directory" });
    expect(dialog).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Domain name"), "acme.example");
    expect(screen.getByLabelText("Servers")).toHaveValue("ldaps://acme.example:636");
    expect(screen.getByLabelText("Base DN")).toHaveValue("DC=acme,DC=example");
    expect(screen.getByLabelText("Service account")).toHaveValue("svc-swarmforge@acme.example");
    // The service-account script names the domain.
    expect(screen.getByText(/svc-swarmforge@acme\.example' `/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Service account password"), "s3cret");
    await userEvent.click(screen.getByRole("button", { name: "Connect" }));
    await waitFor(() => expect(added).toHaveBeenCalled());
    expect(added.mock.calls[0][0]).toMatchObject({
      name: "Active Directory",
      servers: ["ldaps://acme.example:636"],
      base_dn: "DC=acme,DC=example",
      bind_dn: "svc-swarmforge@acme.example",
      bind_password: "s3cret",
      user_filters: ["sAMAccountName", "userPrincipalName", "mail"],
      root_ca_pem: null,
      auto_create_users: true,
    });
    // Then: try it with a person from the directory.
    expect(await screen.findByText(/is connected and shows/)).toBeInTheDocument();
    expect(screen.getByLabelText("User name in the directory")).toBeInTheDocument();
  });

  it("still offers the full LDAP form", async () => {
    mockApi({ ...SIGNED_IN, "/v1/org/identity": { ...IDENTITY, providers: [] } });
    renderAt("/sign-in");
    await userEvent.click(await screen.findByRole("button", { name: /^OpenLDAP/ }));
    await userEvent.click(screen.getByRole("button", { name: "The full form" }));
    expect(screen.getByLabelText("User object classes")).toHaveValue("inetOrgPerson");
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("shows why passwords can't be turned off yet", async () => {
    mockApi({
      ...SIGNED_IN,
      "/v1/org/identity": IDENTITY,
      "/v1/org/identity/login": () =>
        new Response(JSON.stringify({ detail: "turning off passwords would lock you out" }), { status: 409 }),
    });
    renderAt("/sign-in");
    await userEvent.click(await screen.findByRole("checkbox", { name: "Password sign-in" }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("turning off passwords would lock you out")).toBeInTheDocument();
  });

  it("says so when identity management isn't set up", async () => {
    mockApi({
      ...SIGNED_IN,
      "/v1/org/identity": { configured: false, org: null, login: null, providers: null, shared_providers: null, sign_in_scope: null },
    });
    renderAt("/sign-in");
    expect(await screen.findByText(/isn.t connected to identity management/)).toBeInTheDocument();
  });
});

describe("people waiting for a role", () => {
  it("lists people the directory created and gives one a role", async () => {
    const given = vi.fn();
    const person = {
      user_id: "u9",
      grant_id: "",
      role: "none",
      roles: [],
      email: "alice@acme.example",
      username: "alice",
      display_name: "Alice",
      state: "active",
      is_you: false,
      system_admin: false,
    };
    mockApi({
      ...SIGNED_IN,
      "/v1/members": [],
      "/v1/api-keys": [],
      "/v1/members/without-access": [person],
      "/v1/members/without-access/u9": (_p: string, init?: RequestInit) => {
        given(init?.method, body(init));
        return { ...person, role: "editor", roles: ["editor"], grant_id: "g9" };
      },
    });
    renderAt("/members");
    expect(await screen.findByText("Waiting for a role")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Role: Alice" }), "editor");
    await userEvent.click(screen.getByRole("button", { name: "Give role" }));
    await waitFor(() => expect(given).toHaveBeenCalledWith("POST", { role: "editor" }));
    expect(await screen.findByText(/Alice now has the role/)).toBeInTheDocument();
  });
});
