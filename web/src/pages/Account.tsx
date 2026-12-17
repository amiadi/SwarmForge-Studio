// The signed-in person's own account security: password, an
// authenticator app (TOTP), the places they're signed in, and their
// personal API keys (./ApiKeys.tsx). The API
// passes these to Zitadel's user APIs (app/api/routers/account.py);
// when it isn't set up for that (501) the page points to Zitadel's
// own console instead.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import QRCode from "qrcode";
import { useState } from "react";
import type { FormEvent } from "react";
import { ApiError, api } from "../lib/api";
import { loadConfig } from "../lib/auth";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import type { Account as AccountInfo, SignedInPlace } from "../lib/types";
import { ApiKeysSection } from "./ApiKeys";
import { ErrorNote, Loading, PageHead } from "./common";

const OTHER_METHODS = ["passkey", "identity_provider", "security_key", "sms_code", "email_code"] as const;

function PasswordForm() {
  const { t } = useI18n();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const change = useMutation({
    mutationFn: () =>
      api<void>("/v1/me/account/password", { body: { current_password: current, new_password: next } }),
    onSuccess: () => {
      setCurrent("");
      setNext("");
      setAgain("");
    },
  });
  const short = next.length > 0 && next.length < 8;
  const differ = again.length > 0 && again !== next;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (short || differ || !current || !next) return;
    change.mutate();
  };
  const wrong = change.error instanceof ApiError && change.error.status === 400;
  return (
    <form onSubmit={submit} className="stack">
      <label className="field">
        <span>{t("currentPassword")}</span>
        <input className="in" type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} required />
      </label>
      <label className="field">
        <span>{t("newPassword")}</span>
        <input className="in"
          type="password"
          autoComplete="new-password"
          minLength={8}
          value={next}
          onChange={(e) => setNext(e.target.value)}
          aria-invalid={short}
          required
        />
        {short && <small className="bad">{t("passwordShort")}</small>}
      </label>
      <label className="field">
        <span>{t("repeatPassword")}</span>
        <input className="in"
          type="password"
          autoComplete="new-password"
          value={again}
          onChange={(e) => setAgain(e.target.value)}
          aria-invalid={differ}
          required
        />
        {differ && <small className="bad">{t("passwordsDiffer")}</small>}
      </label>
      {wrong ? <div className="note bad" role="alert">{t("wrongPassword")}</div> : <ErrorNote error={change.error} />}
      {change.isSuccess && <p className="ok" role="status">{t("passwordChanged")}</p>}
      <div className="row">
        <button className="btn pri" disabled={change.isPending || short || differ}>
          {t("changePassword")}
        </button>
      </div>
    </form>
  );
}

function Totp({ on, hasPassword }: { on: boolean; hasPassword: boolean }) {
  const { t } = useI18n();
  const client = useQueryClient();
  const [qr, setQr] = useState<string | null>(null);
  const [secret, setSecret] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const refresh = () => client.invalidateQueries({ queryKey: ["account"] });
  const start = useMutation({
    mutationFn: () => api<{ uri: string; secret: string }>("/v1/me/account/totp", { method: "POST" }),
    onSuccess: async (started) => {
      setSecret(started.secret);
      setQr(await QRCode.toDataURL(started.uri, { margin: 1, width: 200 }));
    },
  });
  const verify = useMutation({
    mutationFn: () => api<void>("/v1/me/account/totp/verify", { body: { code } }),
    onSuccess: () => {
      setQr(null);
      setSecret(null);
      setCode("");
      refresh();
    },
  });
  const remove = useMutation({
    mutationFn: () => api<void>("/v1/me/account/totp/remove", { body: { password } }),
    onSuccess: () => {
      setPassword("");
      refresh();
    },
  });
  if (on) {
    return (
      <form
        className="stack"
        onSubmit={(e) => {
          e.preventDefault();
          if (password) remove.mutate();
        }}
      >
        <p>
          <span className="badge ok">{t("totpOn")}</span>
        </p>
        {verify.isSuccess && <p className="ok" role="status">{t("totpDone")}</p>}
        {hasPassword && (
          <>
            <label className="field">
              <span>{t("totpRemoveHint")}</span>
              <input className="in" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
            </label>
            <ErrorNote error={remove.error} />
            <div className="row">
              <button className="btn danger" disabled={remove.isPending || !password}>
                {t("totpRemove")}
              </button>
            </div>
          </>
        )}
      </form>
    );
  }
  return (
    <div className="stack">
      <p>
        <span className="badge mut">{t("totpOff")}</span>
      </p>
      {remove.isSuccess && <p className="ok" role="status">{t("totpRemoved")}</p>}
      <ErrorNote error={start.error ?? verify.error} />
      {secret ? (
        <form
          className="stack"
          onSubmit={(e) => {
            e.preventDefault();
            verify.mutate();
          }}
        >
          <p>{t("totpScan")}</p>
          {qr && <img className="qr" src={qr} alt="" width={200} height={200} />}
          <p className="muted">
            {t("totpSecret")} <code className="ltr">{secret}</code>
          </p>
          <label className="field">
            <span>{t("totpCode")}</span>
            <input className="in"
              inputMode="numeric"
              autoComplete="one-time-code"
              pattern="[0-9]{6,8}"
              maxLength={8}
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
              required
            />
          </label>
          <div className="row">
            <button className="btn pri" disabled={verify.isPending || code.length < 6}>
              {t("totpVerify")}
            </button>
            <button
              type="button"
              className="btn"
              onClick={() => {
                setSecret(null);
                setQr(null);
              }}
            >
              {t("cancel")}
            </button>
          </div>
        </form>
      ) : (
        <div className="row">
          <button className="btn pri" disabled={start.isPending} onClick={() => start.mutate()}>
            {t("totpAdd")}
          </button>
        </div>
      )}
    </div>
  );
}

function Places() {
  const { t, relative } = useI18n();
  const client = useQueryClient();
  const places = useQuery({ queryKey: ["places"], queryFn: () => api<SignedInPlace[]>("/v1/me/account/sessions") });
  const signOut = useMutation({
    mutationFn: (id: string) => api<void>(`/v1/me/account/sessions/${encodeURIComponent(id)}`, { method: "DELETE" }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["places"] }),
  });
  if (places.isLoading) return <Loading />;
  return (
    <>
      <ErrorNote error={places.error ?? signOut.error} />
      {places.data?.length ? (
        <ul className="list">
          {places.data.map((p) => (
            <li className="item" key={p.id}>
              <div className="t">
                <span className="ltr">{p.user_agent || t("unknownDevice")}</span>
                <small>
                  {[p.ip, p.last_used_at && `${t("lastActive")} ${relative(p.last_used_at)}`].filter(Boolean).join(" · ")}
                </small>
              </div>
              <button className="btn sm" disabled={signOut.isPending} onClick={() => signOut.mutate(p.id)}>
                {t("signOutPlace")}
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="empty">{t("noPlaces")}</p>
      )}
    </>
  );
}

export function Account() {
  const { t } = useI18n();
  const config = useQuery({ queryKey: ["config"], queryFn: () => loadConfig(), staleTime: Infinity });
  const account = useQuery({
    queryKey: ["account"],
    queryFn: () => api<AccountInfo>("/v1/me/account"),
    retry: (count, error) => !(error instanceof ApiError && error.status === 501) && count < 2,
  });
  const console = config.data ? `${config.data.authority}/ui/console` : null;
  const consoleLink = console && (
    <a className="btn sm" href={console} target="_blank" rel="noreferrer">
      {t("openZitadel")}
    </a>
  );
  const notConfigured = account.error instanceof ApiError && account.error.status === 501;
  const data = account.data;
  const others = data?.methods.filter((m): m is (typeof OTHER_METHODS)[number] =>
    (OTHER_METHODS as readonly string[]).includes(m),
  );
  return (
    <div className="wrap narrow">
      <PageHead title={t("accountTitle")} sub={t("accountSub")} />
      {account.isLoading && <Loading />}
      {notConfigured ? (
        <div className="note" role="status">
          <span className="grow">{t("accountNotConfigured")}</span>
          {consoleLink}
        </div>
      ) : (
        <ErrorNote error={account.error} onRetry={() => account.refetch()} />
      )}
      {data && (
        <>
          <section className="panel">
            <h2>{t("profile")}</h2>
            <dl className="facts">
              {data.display_name && (
                <>
                  <dt>{t("name")}</dt>
                  <dd>{data.display_name}</dd>
                </>
              )}
              <dt>{t("loginName")}</dt>
              <dd className="ltr">{data.login_name ?? data.user_id}</dd>
              {data.email && (
                <>
                  <dt>{t("email")}</dt>
                  <dd>
                    <span className="ltr">{data.email}</span>{" "}
                    <span className={`badge ${data.email_verified ? "ok" : "need"}`}>
                      {t(data.email_verified ? "verified" : "notVerified")}
                    </span>
                  </dd>
                </>
              )}
            </dl>
            {others && others.length > 0 && (
              <p className="muted">
                {t("otherMethods", { list: others.map((m) => t(`m_${m}` as Key)).join(", ") })}
              </p>
            )}
          </section>
          <section className="panel">
            <h2>{t("password")}</h2>
            {data.has_password ? <PasswordForm /> : <p className="muted">{t("noPassword")}</p>}
          </section>
          <section className="panel">
            <h2>{t("totp")}</h2>
            <Totp on={data.methods.includes("totp")} hasPassword={data.has_password} />
            <p className="muted">
              {t("passkeysInZitadel")} {consoleLink}
            </p>
          </section>
          <section className="panel">
            <h2>{t("places")}</h2>
            <p className="muted">{t("placesHint")}</p>
            <Places />
          </section>
        </>
      )}
      {/* Keys live in SwarmForge, not Zitadel: shown even when the
          account settings above aren't set up. */}
      {!account.isLoading && <ApiKeysSection />}
    </div>
  );
}
