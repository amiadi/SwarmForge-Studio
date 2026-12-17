// The Mail page against a mocked API: setting up a mailbox, checking it,
// and a viewer seeing it read-only.
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { resetConfigForTests } from "../lib/auth";
import type { MailAccount } from "../lib/types";
import { SIGNED_IN, mockApi, renderAt } from "../test-utils";
import { EMPTY_MAIL, allowLines, toMailBody, toMailForm } from "./Mail";

const ACCOUNT: MailAccount = {
  id: "m1",
  org_id: "org-1",
  from_address: "bot@example.com",
  display_name: "Bot",
  username: "bot@example.com",
  has_password: true,
  secret_hint: "…xy",
  smtp_host: "smtp.example.com",
  smtp_port: 587,
  smtp_security: "starttls",
  send_enabled: true,
  allowed_recipients: ["dana@example.com", "@corp.example"],
  imap_host: "imap.example.com",
  imap_port: 993,
  imap_security: "tls",
  imap_folder: "INBOX",
  read_enabled: true,
  created_by: "u1",
  created_at: "2026-12-17T00:00:00Z",
  updated_at: "2026-12-17T00:00:00Z",
};

const notFound = () => new Response(JSON.stringify({ detail: "no mail account" }), { status: 404 });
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

describe("mail form helpers", () => {
  it("splits the allowlist by lines and commas", () => {
    expect(allowLines(" a@b.co \n\n@corp.example, c@d.co\n")).toEqual(["a@b.co", "@corp.example", "c@d.co"]);
  });

  it("leaves the password out when none is typed, so the saved one stays", () => {
    const sent = toMailBody(toMailForm(ACCOUNT));
    expect(sent).not.toHaveProperty("password");
    expect(sent.allowed_recipients).toEqual(["dana@example.com", "@corp.example"]);
    expect(sent.smtp_port).toBe(587);
    expect(toMailBody({ ...EMPTY_MAIL, password: "s3cret" }).password).toBe("s3cret");
  });
});

describe("mail page", () => {
  it("saves a new mailbox with its allowlist", async () => {
    const saved = vi.fn();
    mockApi({
      ...SIGNED_IN,
      "/v1/mail-account": (_p: string, init?: RequestInit) => {
        if (init?.method === "PUT") {
          saved(body(init));
          return { ...ACCOUNT, read_enabled: false, imap_host: null };
        }
        return notFound();
      },
    });
    renderAt("/mail");
    expect(await screen.findByText("No mailbox is saved in this space yet.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("From address"), "bot@example.com");
    await userEvent.type(screen.getByLabelText("Password or app password"), "app-pass");
    await userEvent.type(screen.getByLabelText("Server"), "smtp.example.com");
    await userEvent.type(screen.getByLabelText("Allowed recipients"), "Dana@Example.com{enter}@corp.example");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(saved).toHaveBeenCalledWith(
        expect.objectContaining({
          from_address: "bot@example.com",
          password: "app-pass",
          smtp_host: "smtp.example.com",
          smtp_port: 587,
          smtp_security: "starttls",
          allowed_recipients: ["Dana@Example.com", "@corp.example"],
          read_enabled: false,
        }),
      ),
    );
    expect(await screen.findByRole("button", { name: "Check connection" })).toBeInTheDocument();
  });

  it("checks the connection and shows each side", async () => {
    mockApi({
      ...SIGNED_IN,
      "/v1/mail-account": ACCOUNT,
      "/v1/mail-account/check": { smtp: { ok: true, error: null }, imap: { ok: false, error: "login failed" } },
    });
    renderAt("/mail");
    expect(await screen.findByText("Saved password: …xy")).toBeInTheDocument();
    expect(screen.getByLabelText("New password (empty: keep the current one)")).not.toBeRequired();
    await userEvent.click(screen.getByRole("button", { name: "Check connection" }));
    expect(await screen.findByText(/Doesn't work: login failed/)).toBeInTheDocument();
    expect(screen.getByText(/Sending \(SMTP\): Works/)).toBeInTheDocument();
  });

  it("shows a viewer the settings without letting them change anything", async () => {
    mockApi({
      ...SIGNED_IN,
      "/v1/me/orgs": [{ id: "org-1", name: "Acme", roles: ["viewer"], personal: false, home: true }],
      "/v1/me": { user_id: "u2", org_id: "org-1", roles: ["viewer"], system_admin: false },
      "/v1/mail-account": ACCOUNT,
    });
    renderAt("/mail");
    expect(await screen.findByText("Only an admin can change the mail settings.")).toBeInTheDocument();
    expect(screen.getByLabelText("From address")).toBeDisabled();
    expect(screen.getByLabelText("From address")).toHaveValue("bot@example.com");
    expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
  });
});
