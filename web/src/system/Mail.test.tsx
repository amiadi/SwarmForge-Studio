// System mail: provider cards, the steps beside the form, a check from
// the server before saving.
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";
import { guessProvider, mailBody } from "./Mail";

beforeEach(() => {
  resetConfigForTests();
  sessionStorage.setItem("sf.tokens", JSON.stringify({ access_token: "tok", expires_at: Date.now() + 600_000 }));
  localStorage.setItem("sf.adminMode", "on");
});

afterEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  vi.restoreAllMocks();
});

const ROOT = {
  ...SIGNED_IN,
  "/v1/me": { user_id: "u1", org_id: "org-1", roles: ["admin"], system_admin: true },
};

const FORM = { address: " bot@gmail.com ", password: "abcd efgh", host: "", user: "", tls: true, senderName: "", replyTo: "" };

describe("system mail", () => {
  it("builds the body for each provider", () => {
    expect(mailBody("gmail", FORM)).toEqual({ gmail: "bot@gmail.com", password: "abcd efgh", sender_name: "SwarmForge Studio", reply_to: null });
    expect(mailBody("m365", { ...FORM, address: "noreply@acme.example" })).toMatchObject({
      host: "smtp.office365.com:587",
      user: "noreply@acme.example",
      sender_address: "noreply@acme.example",
      tls: true,
    });
    expect(mailBody("smtp", { ...FORM, address: "a@b.co", host: "relay.internal:25", password: "", tls: false })).toMatchObject({
      host: "relay.internal:25",
      user: null,
      password: null,
      tls: false,
    });
    expect(guessProvider(null)).toBe("gmail");
    expect(guessProvider({ host: "smtp.office365.com:587" } as never)).toBe("m365");
    expect(guessProvider({ host: "mail.acme:587" } as never)).toBe("smtp");
    expect(guessProvider({ host: "smtp.gmail.com.evil.example:587" } as never)).toBe("smtp");
  });

  it("says when nothing is set, walks through Gmail, checks, sends a test and saves", async () => {
    const calls: { path: string; method: string; body: unknown }[] = [];
    let saved = false;
    const record = (path: string, init?: RequestInit) => calls.push({ path, method: init?.method ?? "GET", body: init?.body ? JSON.parse(String(init.body)) : null });
    mockApi({
      ...ROOT,
      "/v1/admin/mail": (path: string, init?: RequestInit) => {
        record(path, init);
        if (init?.method === "PUT") {
          saved = true;
          return { id: "smtp-1", active: true, host: "smtp.gmail.com:465", user: "bot@gmail.com", sender_address: "bot@gmail.com", sender_name: "SwarmForge Studio", reply_to: "", tls: true };
        }
        return { settings_configured: true, mail: saved ? { id: "smtp-1", active: true, host: "smtp.gmail.com:465", user: "bot@gmail.com", sender_address: "bot@gmail.com", sender_name: "SwarmForge Studio", reply_to: "", tls: true } : null };
      },
      "/v1/admin/mail/check": (path: string, init?: RequestInit) => {
        record(path, init);
        return { ok: true, sent: true, error: null };
      },
    });
    renderAt("/system/mail");
    expect(await screen.findByText(/No mail server yet/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("radio", { name: /Gmail or Google Workspace/ }));
    expect(screen.getByRole("link", { name: /Open Google's app passwords/ })).toHaveAttribute("href", "https://myaccount.google.com/apppasswords");
    await userEvent.type(screen.getByLabelText("Address"), "bot@gmail.com");
    await userEvent.type(screen.getByLabelText("App password"), "abcd efgh ijkl mnop");
    await userEvent.type(screen.getByLabelText("Send a test email to"), "me@acme.example");
    await userEvent.click(screen.getByRole("button", { name: "Check and send a test email" }));
    expect(await screen.findByText(/a test email went to me@acme.example/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save and turn on" }));
    expect(await screen.findByText("System mail is saved and on.")).toBeInTheDocument();
    const check = calls.find((c) => c.path === "/v1/admin/mail/check")!;
    expect(check.body).toMatchObject({ gmail: "bot@gmail.com", send_to: "me@acme.example" });
    expect(calls.find((c) => c.method === "PUT")!.body).toMatchObject({ gmail: "bot@gmail.com", password: "abcd efgh ijkl mnop" });
    await waitFor(() => expect(screen.getByText("Active")).toBeInTheDocument());
  });

  it("shows Microsoft 365's steps and why a refused password is likely", async () => {
    mockApi({
      ...ROOT,
      "/v1/admin/mail": { settings_configured: true, mail: null },
      "/v1/admin/mail/check": { ok: false, sent: false, error: "the server refused the user name or password" },
    });
    renderAt("/system/mail");
    await userEvent.click(await screen.findByRole("radio", { name: /Microsoft 365/ }));
    expect(screen.getByText(/Set-CASMailbox/)).toBeInTheDocument();
    expect(screen.getByText(/end of December 2026/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Mailbox"), "noreply@acme.example");
    await userEvent.type(screen.getByLabelText("Password"), "x");
    await userEvent.clear(screen.getByLabelText("Send a test email to"));
    await userEvent.click(screen.getByRole("button", { name: "Check connection" }));
    expect(await screen.findByText("The check failed: the server refused the user name or password")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save without a check" })).toBeEnabled();
  });

  it("says when Zitadel's settings account is missing", async () => {
    mockApi({ ...ROOT, "/v1/admin/mail": { settings_configured: false, mail: null } });
    renderAt("/system/mail");
    expect(await screen.findByText(/system mail can't be changed here/)).toBeInTheDocument();
    expect(screen.queryByRole("radio")).not.toBeInTheDocument();
  });
});
