// The sign-up page (/app/signup), signed out, against a mocked API.
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import type { SignupInfo } from "../lib/types";
import { sha256 } from "../lib/sha256";
import { CONFIG, mockApi, renderAt } from "../test-utils";
import { canSend } from "./SignUp";

const OPEN: SignupInfo = {
  open: true,
  kinds: ["individual", "org"],
  terms_url: "https://example.com/terms",
  privacy_url: "https://example.com/privacy",
  terms_version: "3",
};
const CLOSED: SignupInfo = { open: false, kinds: [], terms_url: null, privacy_url: null, terms_version: "1" };
const body = (init?: RequestInit) => JSON.parse(String(init?.body));

// A puzzle like the server's, with a small range so tests are quick.
async function puzzle(number = 42) {
  const salt = "00112233445566778899aabb?expires=9999999999";
  const bytes = await sha256(`${salt}${number}`);
  const challenge = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return { algorithm: "SHA-256", challenge, salt, signature: "sig", maxnumber: 100 };
}

beforeEach(() => resetConfigForTests());

afterEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  vi.restoreAllMocks();
});

async function fillIn(user: ReturnType<typeof userEvent.setup>) {
  await user.type(await screen.findByLabelText("First name"), "Dana");
  await user.type(screen.getByLabelText("Last name"), "Levi");
  await user.type(screen.getByLabelText("Email"), "dana@acme.example");
}

async function accept(user: ReturnType<typeof userEvent.setup>) {
  const boxes = screen.getAllByRole("checkbox");
  for (const box of boxes) await user.click(box);
}

describe("sign-up page", () => {
  it("says sign-up is closed and offers sign-in", async () => {
    mockApi({ "/app/config.json": CONFIG, "/v1/signup": CLOSED });
    renderAt("/signup");
    expect(await screen.findByText(/Sign-up isn't open/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument();
  });

  it("sends an individual's sign-up and then only says to check the mailbox", async () => {
    let sent: Record<string, unknown> | null = null;
    mockApi({
      "/app/config.json": CONFIG,
      "/v1/signup/challenge": await puzzle(),
      "/v1/signup": (_path: string, init?: RequestInit) => {
        if (init?.method === "POST") {
          sent = body(init);
          return new Response(JSON.stringify({ status: "check_email" }), { status: 202 });
        }
        return OPEN;
      },
    });
    const user = userEvent.setup();
    renderAt("/signup");
    await fillIn(user);
    const send = screen.getByRole("button", { name: "Create the account" });
    expect(send).toBeDisabled(); // nothing accepted yet
    await accept(user);
    await user.click(send);
    expect(await screen.findByText("Check your email")).toBeInTheDocument();
    expect(sent).toEqual({
      kind: "individual",
      given_name: "Dana",
      family_name: "Levi",
      email: "dana@acme.example",
      org_name: null,
      accept_terms: true,
      accept_privacy: true,
      terms_version: "3",
      proof: { ...(await puzzle()), number: 42 },
      captcha_token: null,
    });
  });

  it("asks for the organization's name and says when it's taken", async () => {
    mockApi({
      "/app/config.json": CONFIG,
      "/v1/signup/challenge": await puzzle(),
      "/v1/signup": (_path: string, init?: RequestInit) =>
        init?.method === "POST"
          ? new Response(JSON.stringify({ detail: "taken" }), { status: 409 })
          : OPEN,
    });
    const user = userEvent.setup();
    renderAt("/signup");
    await user.click(await screen.findByLabelText(/A new organization/));
    await fillIn(user);
    await user.type(screen.getByLabelText("Organization name"), "Acme");
    await accept(user);
    await user.click(screen.getByRole("button", { name: "Create the organization" }));
    expect(await screen.findByText(/already exists/)).toBeInTheDocument();
  });

  it("waits for the outside check when the system admin turned one on", async () => {
    // No real script: the provider is never reached from a test.
    vi.spyOn(document.head, "appendChild").mockImplementation(
      ((node: Node) => node) as typeof document.head.appendChild,
    );
    mockApi({
      "/app/config.json": CONFIG,
      "/v1/signup": { ...OPEN, captcha: { provider: "turnstile", site_key: "site-1" } },
    });
    const user = userEvent.setup();
    const { container } = renderAt("/signup");
    await fillIn(user);
    await accept(user);
    expect(container.querySelector(".captcha")).not.toBeNull();
    expect(screen.getByRole("button", { name: "Create the account" })).toBeDisabled();
  });

  it("links the terms and the privacy notice in a new tab", async () => {
    mockApi({ "/app/config.json": CONFIG, "/v1/signup": OPEN });
    renderAt("/signup");
    const terms = await screen.findByRole("link", { name: "terms of use" });
    expect(terms).toHaveAttribute("href", "https://example.com/terms");
    expect(terms).toHaveAttribute("target", "_blank");
    expect(screen.getByRole("link", { name: "privacy notice" })).toHaveAttribute(
      "href",
      "https://example.com/privacy",
    );
  });
});

describe("canSend", () => {
  const base = {
    kind: "org" as const,
    given_name: "Dana",
    family_name: "Levi",
    email: "dana@acme.example",
    org_name: "Acme",
    accept_terms: true,
    accept_privacy: true,
  };
  it("needs both acceptances, a real address and an org name", () => {
    expect(canSend(base)).toBe(true);
    expect(canSend({ ...base, accept_privacy: false })).toBe(false);
    expect(canSend({ ...base, email: "dana" })).toBe(false);
    expect(canSend({ ...base, org_name: "A" })).toBe(false);
    expect(canSend({ ...base, kind: "individual", org_name: "" })).toBe(true);
  });
});

describe("signed out", () => {
  it("shows a welcome with both ways in when sign-up is open", async () => {
    mockApi({ "/app/config.json": CONFIG, "/v1/signup": OPEN });
    renderAt("/");
    expect(await screen.findByText("Welcome to SwarmForge Studio")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Create an account" })).toHaveAttribute("href", "/signup");
    await waitFor(() => expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument());
  });
});
