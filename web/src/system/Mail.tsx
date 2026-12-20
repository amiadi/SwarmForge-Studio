// /app/system/mail: the installation's own mail (invitations, password
// resets, sign-in codes). Pick a provider, follow its steps beside the
// form, check the connection (and send a test) from this server, then
// save it to Zitadel.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { idClaims } from "../lib/auth";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { ErrorNote, Loading } from "../pages/common";
import { CopyButton, SysHead } from "./common";

type Provider = "gmail" | "m365" | "smtp";

interface MailRead {
  id: string;
  active: boolean;
  host: string;
  user: string;
  sender_address: string;
  sender_name: string;
  reply_to: string;
  tls: boolean;
}

interface MailStatus {
  settings_configured: boolean;
  mail: MailRead | null;
}

interface Checked {
  ok: boolean;
  sent: boolean;
  error: string | null;
}

export interface MailForm {
  address: string;
  password: string;
  host: string;
  user: string;
  tls: boolean;
  senderName: string;
  replyTo: string;
}

const M365_HOST = "smtp.office365.com:587";
const M365_POWERSHELL = "Set-CASMailbox -Identity <mailbox> -SmtpClientAuthenticationDisabled $false";

/** The body PUT /v1/admin/mail and POST /v1/admin/mail/check take. */
export function mailBody(provider: Provider, form: MailForm): Record<string, unknown> {
  const common = {
    password: form.password || null,
    sender_name: form.senderName || "SwarmForge Studio",
    reply_to: form.replyTo.trim() || null,
  };
  if (provider === "gmail") return { ...common, gmail: form.address.trim() };
  if (provider === "m365") {
    const address = form.address.trim();
    return { ...common, host: M365_HOST, user: address, sender_address: address, tls: true };
  }
  return {
    ...common,
    host: form.host.trim(),
    user: form.user.trim() || null,
    sender_address: form.address.trim(),
    tls: form.tls,
  };
}

export function guessProvider(mail: MailRead | null): Provider {
  if (!mail) return "gmail";
  // The host name alone, without its port: only a card to open is chosen here.
  const name = mail.host.replace(/:\d+$/, "").toLowerCase();
  if (name === "smtp.gmail.com") return "gmail";
  if (name === "smtp.office365.com") return "m365";
  return "smtp";
}

/** Text with **bold** parts (what to click or pick). */
function Bold({ text }: { text: string }) {
  const parts = text.split(/\*\*(.+?)\*\*/g);
  return <>{parts.map((part, i) => (i % 2 ? <strong key={i}>{part}</strong> : part))}</>;
}

function Guide({ provider }: { provider: Provider }) {
  const { t } = useI18n();
  const steps: Key[] = provider === "gmail" ? ["smg_1", "smg_2", "smg_3", "smg_4"] : provider === "m365" ? ["smm_1", "smm_2", "smm_3", "smm_4"] : ["sms_1", "sms_2", "sms_3"];
  return (
    <div className="guide">
      <h3>{t("smSteps")}</h3>
      <ol>
        {steps.map((key) => (
          <li key={key}>
            <Bold text={t(key)} />
            {key === "smm_3" && (
              <div className="copyline">
                <code className="ltr grow" dir="ltr">
                  {M365_POWERSHELL}
                </code>
                <CopyButton text={M365_POWERSHELL} />
              </div>
            )}
          </li>
        ))}
      </ol>
      {provider === "gmail" && (
        <>
          <p className="hint">{t("smg_note")}</p>
          <a className="btn sm" href="https://myaccount.google.com/apppasswords" target="_blank" rel="noreferrer">
            {t("smg_link")} ↗
          </a>
        </>
      )}
      {provider === "m365" && (
        <>
          <div className="note" role="note">
            <span className="grow">{t("smm_warn")}</span>
          </div>
          <a
            className="btn sm"
            href="https://learn.microsoft.com/en-us/exchange/clients-and-mobile-in-exchange-online/authenticated-client-smtp-submission"
            target="_blank"
            rel="noreferrer"
          >
            {t("smm_link")} ↗
          </a>
        </>
      )}
    </div>
  );
}

function Setup({ provider, current, onSaved }: { provider: Provider; current: MailRead | null; onSaved: () => void }) {
  const { t } = useI18n();
  const same = current && guessProvider(current) === provider ? current : null;
  const [form, setForm] = useState<MailForm>({
    address: same ? same.sender_address : "",
    password: "",
    host: same && provider === "smtp" ? same.host : "",
    user: same && provider === "smtp" ? same.user : "",
    tls: same ? same.tls : true,
    senderName: same?.sender_name || "SwarmForge Studio",
    replyTo: same?.reply_to || "",
  });
  const [testTo, setTestTo] = useState(String(idClaims().email ?? ""));
  const set = (patch: Partial<MailForm>) => setForm((f) => ({ ...f, ...patch }));
  const check = useMutation({
    mutationFn: (send: boolean) =>
      api<Checked>("/v1/admin/mail/check", { body: { ...mailBody(provider, form), send_to: send && testTo.trim() ? testTo.trim() : null } }),
  });
  const save = useMutation({
    mutationFn: () => api<MailRead>("/v1/admin/mail", { method: "PUT", body: mailBody(provider, form) }),
    onSuccess: onSaved,
  });
  const needsPassword = provider !== "smtp" || Boolean(form.user.trim());
  const ready =
    Boolean(form.address.trim()) && (provider !== "smtp" || Boolean(form.host.trim())) && (!needsPassword || Boolean(form.password) || Boolean(same));
  const canCheck = ready && (!needsPassword || Boolean(form.password));
  const passwordLabel = provider === "gmail" ? t("smAppPassword") : t("smPassword");
  return (
    <div className="cols even setup">
      <Guide provider={provider} />
      <form
        className="mailform"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        {provider === "smtp" && (
          <div className="f2">
            <div className="field">
              <label htmlFor="sm-host">{t("smHost")}</label>
              <input id="sm-host" className="in ltr" dir="ltr" value={form.host} placeholder="smtp.example.com:587" onChange={(e) => set({ host: e.target.value })} />
            </div>
            <div className="field">
              <label htmlFor="sm-user">{t("smUser")}</label>
              <input id="sm-user" className="in ltr" dir="ltr" value={form.user} autoComplete="off" onChange={(e) => set({ user: e.target.value })} />
            </div>
          </div>
        )}
        <div className="field">
          <label htmlFor="sm-address">{provider === "smtp" ? t("smSender") : provider === "m365" ? t("smMailbox") : t("smAddress")}</label>
          <input
            id="sm-address"
            className="in ltr"
            dir="ltr"
            type="email"
            value={form.address}
            placeholder={provider === "gmail" ? "swarmforge.mail@gmail.com" : "noreply@example.com"}
            onChange={(e) => set({ address: e.target.value })}
          />
        </div>
        {needsPassword && (
          <div className="field">
            <label htmlFor="sm-password">{passwordLabel}</label>
            <input id="sm-password" className="in ltr" dir="ltr" type="password" autoComplete="new-password" value={form.password} onChange={(e) => set({ password: e.target.value })} />
            {same && <p className="hint">{t("smPasswordKeep")}</p>}
          </div>
        )}
        {provider === "smtp" && (
          <label className="row field">
            <input type="checkbox" checked={form.tls} onChange={(e) => set({ tls: e.target.checked })} />
            {t("smTls")}
          </label>
        )}
        <div className="f2">
          <div className="field">
            <label htmlFor="sm-name">{t("smSenderName")}</label>
            <input id="sm-name" className="in" dir="auto" value={form.senderName} onChange={(e) => set({ senderName: e.target.value })} />
          </div>
          <div className="field">
            <label htmlFor="sm-reply">{t("smReplyTo")}</label>
            <input id="sm-reply" className="in ltr" dir="ltr" type="email" value={form.replyTo} onChange={(e) => set({ replyTo: e.target.value })} />
          </div>
        </div>
        <div className="field">
          <label htmlFor="sm-test">{t("smTestTo")}</label>
          <div className="row">
            <input id="sm-test" className="in ltr grow" dir="ltr" type="email" value={testTo} onChange={(e) => setTestTo(e.target.value)} />
            <button type="button" className="btn" disabled={!canCheck || check.isPending} onClick={() => check.mutate(Boolean(testTo.trim()))}>
              {check.isPending ? t("smChecking") : testTo.trim() ? t("smCheckSend") : t("smCheck")}
            </button>
          </div>
        </div>
        <ErrorNote error={check.error} />
        {check.data &&
          (check.data.ok ? (
            <div className="note good" role="status">
              <span className="grow">{check.data.sent ? t("smCheckSent", { to: testTo.trim() }) : t("smCheckOk")}</span>
            </div>
          ) : (
            <div className="note bad" role="alert">
              <span className="grow">{t("smCheckFailed", { error: check.data.error ?? "" })}</span>
            </div>
          ))}
        <ErrorNote error={save.error} />
        {!check.data?.ok && ready && <p className="hint">{t("smCheckFirst")}</p>}
        <button className="btn pri" disabled={!ready || save.isPending}>
          {check.data?.ok ? t("smSave") : t("smSaveUnchecked")}
        </button>
      </form>
    </div>
  );
}

export function SystemMail() {
  const { t } = useI18n();
  const client = useQueryClient();
  const status = useQuery({ queryKey: ["admin-mail"], queryFn: () => api<MailStatus>("/v1/admin/mail") });
  const [provider, setProvider] = useState<Provider | null>(null);
  const [saved, setSaved] = useState(false);
  const off = useMutation({
    mutationFn: () => api<MailStatus>("/v1/admin/mail/disable", { method: "POST" }),
    onSuccess: (data) => client.setQueryData(["admin-mail"], data),
  });
  const mail = status.data?.mail ?? null;
  const cards: Provider[] = ["gmail", "m365", "smtp"];
  return (
    <div className="wrap system">
      <SysHead icon="mail" title={t("smTitle")} sub={t("smSub")} />
      <ErrorNote error={status.error} onRetry={() => status.refetch()} />
      {status.isLoading && <Loading />}
      {status.data && !status.data.settings_configured && (
        <div className="note" role="status">
          <span className="grow">{t("smNoSettings")}</span>
        </div>
      )}
      {saved && (
        <div className="note good" role="status">
          <span className="grow">{t("smSaved")}</span>
        </div>
      )}
      {status.data?.settings_configured && (
        <>
          {mail ? (
            <section className="panel">
              <div className="row">
                <h2 className="grow">{t("smCurrent")}</h2>
                <span className={`badge ${mail.active ? "ok" : "mut"}`}>{mail.active ? t("smActive") : t("smInactive")}</span>
              </div>
              <dl className="facts">
                <dt>{t("smFrom")}</dt>
                <dd>
                  {mail.sender_name} <span className="ltr">&lt;{mail.sender_address}&gt;</span>
                </dd>
                <dt>{t("smServer")}</dt>
                <dd className="ltr">{mail.host}</dd>
              </dl>
              {mail.active && (
                <button className="btn sm danger" disabled={off.isPending} onClick={() => window.confirm(t("smTurnOffConfirm")) && off.mutate()}>
                  {t("smTurnOff")}
                </button>
              )}
              <ErrorNote error={off.error} />
            </section>
          ) : (
            <div className="note" role="status">
              <span className="grow">{t("smNotSet")}</span>
            </div>
          )}
          <section className="panel">
            <h2>{mail ? t("smChange") : t("smPick")}</h2>
            <div className="grid cards" role="radiogroup" aria-label={t("smPick")}>
              {cards.map((card) => (
                <button
                  key={card}
                  role="radio"
                  aria-checked={provider === card}
                  className={`pcard${provider === card ? " on" : ""}`}
                  onClick={() => {
                    setProvider(card);
                    setSaved(false);
                  }}
                >
                  <strong>{t(`smp_${card}` as Key)}</strong>
                  <small>{t(`smp_${card}Blurb` as Key)}</small>
                </button>
              ))}
            </div>
            {provider && (
              <Setup
                key={provider}
                provider={provider}
                current={mail}
                onSaved={() => {
                  setSaved(true);
                  setProvider(null);
                  void client.invalidateQueries({ queryKey: ["admin-mail"] });
                  void client.invalidateQueries({ queryKey: ["admin-overview"] });
                }}
              />
            )}
          </section>
        </>
      )}
    </div>
  );
}
