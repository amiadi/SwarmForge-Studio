import {
  clearTokens,
  finishSignIn,
  forgetSignInOrg,
  getTokens,
  orgSignInLink,
  rememberOrgFrom,
  safeReturn,
  signIn,
  signInOrg,
  SignInError,
} from "./auth";
import type { WebConfig } from "./auth";

const config: WebConfig = {
  authority: "https://zitadel.example",
  client_id: "web@sf",
  scopes: ["openid", "profile"],
};

afterEach(() => {
  sessionStorage.clear();
  vi.restoreAllMocks();
});

describe("safeReturn", () => {
  it("keeps paths inside the interface", () => {
    expect(safeReturn("/app/runs?status=failed")).toBe("/app/runs?status=failed");
  });
  it.each([null, "", "/v1/me", "https://evil.example/app/", "//evil.example/app/", "/app/\\evil", "/app/callback?code=x"])(
    "sends %s home",
    (path) => {
      expect(safeReturn(path)).toBe("/app/");
    },
  );
});

describe("signing in", () => {
  it("sends the browser to Zitadel with a PKCE challenge", async () => {
    const assign = vi.fn();
    vi.spyOn(window, "location", "get").mockReturnValue({
      ...window.location,
      origin: "https://sf.example",
      pathname: "/app/swarms",
      search: "",
      assign,
    } as Location);
    await signIn(config);
    const url = new URL(assign.mock.calls[0][0] as string);
    expect(url.origin + url.pathname).toBe("https://zitadel.example/oauth/v2/authorize");
    expect(url.searchParams.get("client_id")).toBe("web@sf");
    expect(url.searchParams.get("redirect_uri")).toBe("https://sf.example/app/callback");
    expect(url.searchParams.get("code_challenge_method")).toBe("S256");
    expect(url.searchParams.get("state")).toBe(sessionStorage.getItem("sf.pkce.state"));
    expect(sessionStorage.getItem("sf.return_to")).toBe("/app/swarms");
  });

  it("signs in as an organization from a shared link, and remembers it", async () => {
    const assign = vi.fn();
    vi.spyOn(window, "location", "get").mockReturnValue({
      ...window.location,
      origin: "https://sf.example",
      pathname: "/app/",
      search: "?org=3125",
      assign,
    } as Location);
    rememberOrgFrom("?org=3125");
    expect(signInOrg()).toBe("3125");
    await signIn(config);
    const url = new URL(assign.mock.calls[0][0] as string);
    expect(url.searchParams.get("scope")!.split(" ")).toContain("urn:zitadel:iam:org:id:3125");
    expect(sessionStorage.getItem("sf.return_to")).toBe("/app/");
    expect(orgSignInLink("3125")).toBe("https://sf.example/app/?org=3125");
    rememberOrgFrom("?org=");
    expect(signInOrg()).toBeNull();
  });

  it("ignores an organization id that isn't one", () => {
    forgetSignInOrg();
    rememberOrgFrom("?org=x%20y%3Cscript");
    expect(signInOrg()).toBeNull();
    rememberOrgFrom("?other=1");
    expect(signInOrg()).toBeNull();
  });

  it("refuses a callback whose state doesn't match", async () => {
    sessionStorage.setItem("sf.pkce.state", "expected");
    sessionStorage.setItem("sf.pkce.verifier", "v");
    const fetchImpl = vi.fn();
    await expect(finishSignIn(config, "?code=c&state=other", fetchImpl)).rejects.toBeInstanceOf(SignInError);
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("passes on Zitadel's error", async () => {
    await expect(finishSignIn(config, "?error=access_denied&error_description=No+role", vi.fn())).rejects.toThrow(
      "No role",
    );
  });

  it("trades the code for tokens and returns to where the user was", async () => {
    sessionStorage.setItem("sf.pkce.state", "s1");
    sessionStorage.setItem("sf.pkce.verifier", "verifier");
    sessionStorage.setItem("sf.return_to", "/app/runs");
    const fetchImpl = vi.fn(async () =>
      new Response(JSON.stringify({ access_token: "at", id_token: "it", expires_in: 600 }), { status: 200 }),
    );
    const back = await finishSignIn(config, "?code=c1&state=s1", fetchImpl as unknown as typeof fetch);
    expect(back).toBe("/app/runs");
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("https://zitadel.example/oauth/v2/token");
    const body = new URLSearchParams(init.body as URLSearchParams);
    expect(body.get("code")).toBe("c1");
    expect(body.get("code_verifier")).toBe("verifier");
    expect(getTokens()?.access_token).toBe("at");
    // Used once only.
    expect(sessionStorage.getItem("sf.pkce.state")).toBeNull();
    clearTokens();
    expect(getTokens()).toBeNull();
  });

  it("treats an expired token as signed out", () => {
    sessionStorage.setItem("sf.tokens", JSON.stringify({ access_token: "a", expires_at: 1000 }));
    expect(getTokens(5000)).toBeNull();
  });
});
