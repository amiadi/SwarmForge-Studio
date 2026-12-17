// Mail: the mailbox this space's agents send and read mail with, through
// the email tools (app/api/routers/mail.py, app/tools/mail.py). One per
// org or personal space. The password is sent once and never shown
// again, only a hint. Every member can see the settings; only an admin
// changes them.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { ApiError, api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { MailAccount, MailCheck, MailSecurity } from "../lib/types";
import { ErrorNote, Loading, PageHead } from "./common";

export interface MailForm {
  from_address: string;
  display_name: string;
  username: string;
  password: string;
  smtp_host: string;
  smtp_port: string;
  smtp_security: MailSecurity;
  send_enabled: boolean;
  allowed: string;
  imap_host: string;
  imap_port: string;
  imap_security: MailSecurity;
  imap_folder: string;
  read_enabled: boolean;
}

export const EMPTY_MAIL: MailForm = {
  from_address: "",
  display_name: "",
  username: "",
  password: "",
  smtp_host: "",
  smtp_port: "587",
  smtp_security: "starttls",
  send_enabled: true,
  allowed: "",
  imap_host: "",
  imap_port: "993",
  imap_security: "tls",
  imap_folder: "INBOX",
  read_enabled: false,
};

export function toMailForm(account: MailAccount): MailForm {
  return {
    from_address: account.from_address,
    display_name: account.display_name ?? "",
    username: account.username,
    password: "",
    smtp_host: account.smtp_host,
    smtp_port: String(account.smtp_port),
    smtp_security: account.smtp_security,
    send_enabled: account.send_enabled,
    allowed: account.allowed_recipients.join("\n"),
    imap_host: account.imap_host ?? "",
    imap_port: String(account.imap_port),
    imap_security: account.imap_security,
    imap_folder: account.imap_folder,
    read_enabled: account.read_enabled,
  };
}

/** One allowlist entry per line (commas work too); blanks dropped. */
export function allowLines(text: string): string[] {
  return text
    .split(/[\n,]/)
    .map((line) => line.trim())
    .filter(Boolean);
}

export function toMailBody(form: MailForm) {
  return {
    from_address: form.from_address.trim(),
    display_name: form.display_name.trim() || null,
    username: form.username.trim() || null,
    ...(form.password ? { password: form.password } : {}),
    smtp_host: form.smtp_host.trim(),
    smtp_port: Number(form.smtp_port),
    smtp_security: form.smtp_security,
    send_enabled: form.send_enabled,
    allowed_recipients: allowLines(form.allowed),
    imap_host: form.imap_host.trim() || null,
    imap_port: Number(form.imap_port),
    imap_security: form.imap_security,
    imap_folder: form.imap_folder.trim() || "INBOX",
    read_enabled: form.read_enabled,
  };
}

function SecuritySelect({ id, value, onChange }: { id: string; value: MailSecurity; onChange: (v: MailSecurity) => void }) {
  const { t } = useI18n();
  return (
    <select id={id} className="in" value={value} onChange={(e) => onChange(e.target.value as MailSecurity)}>
      <option value="starttls">{t("secStarttls")}</option>
      <option value="tls">{t("secTls")}</option>
      <option value="none">{t("secNone")}</option>
    </select>
  );
}

export function Mail() {
  const { t } = useI18n();
  const session = useSession();
  const client = useQueryClient();
  const canChange = session.isAdmin;
  const account = useQuery({
    queryKey: ["mail-account"],
    queryFn: async () => {
      try {
        return await api<MailAccount>("/v1/mail-account");
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) return null; // none saved yet
        throw error;
      }
    },
  });
  const [form, setForm] = useState<MailForm>(EMPTY_MAIL);
  useEffect(() => {
    if (account.data !== undefined) setForm(account.data ? toMailForm(account.data) : EMPTY_MAIL);
  }, [account.data]);
  const set = (patch: Partial<MailForm>) => setForm((f) => ({ ...f, ...patch }));

  const save = useMutation({
    mutationFn: () => api<MailAccount>("/v1/mail-account", { method: "PUT", body: toMailBody(form) }),
    onSuccess: (saved) => client.setQueryData(["mail-account"], saved),
  });
  const check = useMutation({ mutationFn: () => api<MailCheck>("/v1/mail-account/check", { method: "POST" }) });
  const remove = useMutation({
    mutationFn: () => api<void>("/v1/mail-account", { method: "DELETE" }),
    onSuccess: () => {
      check.reset();
      client.setQueryData(["mail-account"], null);
    },
  });

  if (account.isLoading) return <div className="wrap"><Loading /></div>;
  const saved = account.data ?? null;
  return (
    <div className="wrap">
      <PageHead title={t("mailTitle")} sub={t("mailSub")} />
      <ErrorNote error={account.error} onRetry={() => account.refetch()} />
      {!canChange && <div className="note">{t("mailViewOnly")}</div>}
      {!saved && <p className="empty">{t("mailNone")}</p>}
      <form
        className="panel"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <ErrorNote error={save.error ?? remove.error ?? check.error} />
        <fieldset disabled={!canChange} className="plain">
          <h2>{t("mailIdentity")}</h2>
          <div className="f2">
            <div className="field">
              <label className="l" htmlFor="m-from">{t("mailFrom")}</label>
              <input id="m-from" className="in ltr" dir="ltr" type="email" required maxLength={320} value={form.from_address} onChange={(e) => set({ from_address: e.target.value })} />
            </div>
            <div className="field">
              <label className="l" htmlFor="m-name">{t("mailDisplayName")}</label>
              <input id="m-name" className="in" dir="auto" maxLength={200} value={form.display_name} onChange={(e) => set({ display_name: e.target.value })} />
            </div>
            <div className="field">
              <label className="l" htmlFor="m-user">{t("mailUsername")}</label>
              <input id="m-user" className="in ltr" dir="ltr" autoComplete="off" maxLength={320} placeholder={form.from_address} value={form.username} onChange={(e) => set({ username: e.target.value })} />
            </div>
            <div className="field">
              <label className="l" htmlFor="m-pass">{saved?.has_password ? t("mailPasswordReplace") : t("mailPassword")}</label>
              <input id="m-pass" className="in ltr" dir="ltr" type="password" autoComplete="new-password" required={!saved} value={form.password} onChange={(e) => set({ password: e.target.value })} />
              {saved?.secret_hint && <small className="muted">{t("mailPasswordSaved", { hint: saved.secret_hint })}</small>}
            </div>
          </div>

          <h2>{t("mailSending")}</h2>
          <div className="f2">
            <div className="field">
              <label className="l" htmlFor="m-smtp">{t("mailHost")}</label>
              <input id="m-smtp" className="in ltr" dir="ltr" required maxLength={255} placeholder="smtp.example.com" value={form.smtp_host} onChange={(e) => set({ smtp_host: e.target.value })} />
            </div>
            <div className="field">
              <label className="l" htmlFor="m-smtp-port">{t("mailPort")}</label>
              <input id="m-smtp-port" className="in ltr" dir="ltr" type="number" min={1} max={65535} required value={form.smtp_port} onChange={(e) => set({ smtp_port: e.target.value })} />
            </div>
            <div className="field">
              <label className="l" htmlFor="m-smtp-sec">{t("mailSecurity")}</label>
              <SecuritySelect id="m-smtp-sec" value={form.smtp_security} onChange={(v) => set({ smtp_security: v })} />
            </div>
          </div>
          <label className="chip">
            <input type="checkbox" checked={form.send_enabled} onChange={(e) => set({ send_enabled: e.target.checked })} />
            {t("mailSendEnabled")}
          </label>
          <div className="field">
            <label className="l" htmlFor="m-allow">{t("mailAllowlist")}</label>
            <textarea id="m-allow" className="in ltr" dir="ltr" rows={4} placeholder={"name@example.com\n@example.com"} value={form.allowed} onChange={(e) => set({ allowed: e.target.value })} />
            <small className="muted">{t("mailAllowlistHint")}</small>
          </div>

          <h2>{t("mailReading")}</h2>
          <label className="chip">
            <input type="checkbox" checked={form.read_enabled} onChange={(e) => set({ read_enabled: e.target.checked })} />
            {t("mailReadEnabled")}
          </label>
          <div className="f2">
            <div className="field">
              <label className="l" htmlFor="m-imap">{t("mailImapHost")}</label>
              <input id="m-imap" className="in ltr" dir="ltr" maxLength={255} required={form.read_enabled} placeholder="imap.example.com" value={form.imap_host} onChange={(e) => set({ imap_host: e.target.value })} />
            </div>
            <div className="field">
              <label className="l" htmlFor="m-imap-port">{t("mailPort")}</label>
              <input id="m-imap-port" className="in ltr" dir="ltr" type="number" min={1} max={65535} value={form.imap_port} onChange={(e) => set({ imap_port: e.target.value })} />
            </div>
            <div className="field">
              <label className="l" htmlFor="m-imap-sec">{t("mailSecurity")}</label>
              <SecuritySelect id="m-imap-sec" value={form.imap_security} onChange={(v) => set({ imap_security: v })} />
            </div>
            <div className="field">
              <label className="l" htmlFor="m-folder">{t("mailFolder")}</label>
              <input id="m-folder" className="in ltr" dir="ltr" maxLength={200} value={form.imap_folder} onChange={(e) => set({ imap_folder: e.target.value })} />
            </div>
          </div>
        </fieldset>
        {check.data && (
          <div role="status" className="list">
            <small className={check.data.smtp.ok ? "" : "bad"}>
              {t("mailSending")}: {check.data.smtp.ok ? t("mailCheckOk") : t("checkFail", { error: check.data.smtp.error ?? "" })}
            </small>
            {check.data.imap && (
              <small className={check.data.imap.ok ? "" : "bad"}>
                {t("mailReading")}: {check.data.imap.ok ? t("mailCheckOk") : t("checkFail", { error: check.data.imap.error ?? "" })}
              </small>
            )}
          </div>
        )}
        {canChange && (
          <div className="row">
            {save.isSuccess && !save.isPending && <span className="muted" role="status">{t("saved")}</span>}
            <span className="grow" />
            {saved && (
              <>
                <button
                  type="button"
                  className="btn danger"
                  disabled={remove.isPending}
                  onClick={() => window.confirm(t("mailConfirmDelete", { name: saved.from_address })) && remove.mutate()}
                >
                  {t("delete")}
                </button>
                <button type="button" className="btn" disabled={check.isPending} onClick={() => check.mutate()}>
                  {t("mailCheckConn")}
                </button>
              </>
            )}
            <button type="submit" className="btn pri" disabled={save.isPending}>{t("save")}</button>
          </div>
        )}
      </form>
    </div>
  );
}
