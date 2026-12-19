// /app/signup: a person creates their own account, alone or with a new
// organization (POST /v1/signup, app/api/signup.py). No sign-in. Closed
// unless the system admin turned it on; then it says so and offers
// sign-in instead. After sending, the page only says to look in the
// mailbox: the same whether or not the address already had an account.
// Before sending, the page solves the server's puzzle (lib/pow.ts) and,
// when the system admin turned one on, shows an outside check
// (Captcha.tsx); both keep bots from using the form.
import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { ApiError, publicApi } from "../lib/api";
import { solve } from "../lib/pow";
import type { Challenge } from "../lib/pow";
import { useI18n } from "../lib/i18n";
import type { SignupInfo, SignupKind } from "../lib/types";
import { Captcha } from "./Captcha";
import { ErrorNote, Loading } from "./common";

export const SIGNUP_KEY = ["signup-info"];

export function useSignupInfo(enabled = true) {
  return useQuery({
    queryKey: SIGNUP_KEY,
    queryFn: () => publicApi<SignupInfo>("/v1/signup"),
    staleTime: 60_000,
    retry: false,
    enabled,
  });
}

interface Form {
  kind: SignupKind;
  given_name: string;
  family_name: string;
  email: string;
  org_name: string;
  accept_terms: boolean;
  accept_privacy: boolean;
}

/** What POST /v1/signup is sent. */
export function signupBody(form: Form, info: SignupInfo) {
  return {
    kind: form.kind,
    given_name: form.given_name.trim(),
    family_name: form.family_name.trim(),
    email: form.email.trim(),
    org_name: form.kind === "org" ? form.org_name.trim() : null,
    accept_terms: form.accept_terms,
    accept_privacy: form.accept_privacy,
    terms_version: info.terms_version,
  };
}

export function canSend(form: Form): boolean {
  return Boolean(
    form.given_name.trim() &&
      form.family_name.trim() &&
      /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(form.email.trim()) &&
      (form.kind === "individual" || form.org_name.trim().length >= 2) &&
      form.accept_terms &&
      form.accept_privacy,
  );
}

function Page({ children }: { children: ReactNode }) {
  return (
    <main className="center">
      <div className="panel signup">{children}</div>
    </main>
  );
}

export function SignUp({ onSignIn }: { onSignIn: () => void }) {
  const { t } = useI18n();
  const info = useSignupInfo();
  const [form, setForm] = useState<Form>({
    kind: "individual",
    given_name: "",
    family_name: "",
    email: "",
    org_name: "",
    accept_terms: false,
    accept_privacy: false,
  });
  const [captchaToken, setCaptchaToken] = useState<string | null>(null);
  const [captchaError, setCaptchaError] = useState<string | null>(null);
  const send = useMutation({
    mutationFn: async (body: ReturnType<typeof signupBody>) => {
      // A new puzzle for each try: an answer works once.
      const challenge = await publicApi<Challenge>("/v1/signup/challenge");
      const proof = await solve(challenge);
      if (!proof) throw new Error(t("signupPuzzleFailed"));
      return publicApi<{ status: string }>("/v1/signup", {
        method: "POST",
        body: { ...body, proof, captcha_token: captchaToken },
      });
    },
    onError: (error) => {
      // The terms changed since the page was opened: show the new ones.
      if (error instanceof ApiError && error.status === 400 && /terms/i.test(error.message)) {
        setForm((f) => ({ ...f, accept_terms: false, accept_privacy: false }));
        void info.refetch();
      }
    },
  });

  if (info.isLoading) return <Page><Loading /></Page>;
  const offered = info.data;
  if (!offered || !offered.open) {
    return (
      <Page>
        <h1>{t("signupTitle")}</h1>
        <p>{t("signupClosed")}</p>
        <button className="btn pri" onClick={onSignIn}>{t("signIn")}</button>
      </Page>
    );
  }
  if (send.isSuccess) {
    return (
      <Page>
        <h1>{t("signupCheckTitle")}</h1>
        <p>{t("signupCheckText", { email: form.email.trim() })}</p>
        <p className="muted">{t("signupCheckNote")}</p>
        <button className="btn" onClick={onSignIn}>{t("signIn")}</button>
      </Page>
    );
  }
  const kind = offered.kinds.includes(form.kind) ? form.kind : offered.kinds[0];
  const current = { ...form, kind };
  const set = <K extends keyof Form>(key: K, value: Form[K]) => setForm((f) => ({ ...f, [key]: value }));
  const needsCaptcha = Boolean(offered.captcha);
  const ready = canSend(current) && (!needsCaptcha || Boolean(captchaToken));
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (ready) send.mutate(signupBody(current, offered));
  };
  const conflict = send.error instanceof ApiError && send.error.status === 409;
  return (
    <Page>
      <h1>{t("signupTitle")}</h1>
      <p className="muted">{t("signupIntro")}</p>
      <form onSubmit={submit} className="stack">
        {offered.kinds.length > 1 && (
          <fieldset className="kinds">
            <legend>{t("signupKindLabel")}</legend>
            {offered.kinds.map((k) => (
              <label key={k} className={`kind${kind === k ? " on" : ""}`}>
                <input
                  type="radio"
                  name="kind"
                  value={k}
                  checked={kind === k}
                  onChange={() => set("kind", k)}
                />
                <span>
                  <strong>{t(k === "org" ? "signupKindOrg" : "signupKindIndividual")}</strong>
                  <small>{t(k === "org" ? "signupKindOrgHint" : "signupKindIndividualHint")}</small>
                </span>
              </label>
            ))}
          </fieldset>
        )}
        <div className="f2">
          <label className="field">
            <span>{t("signupGivenName")}</span>
            <input
              className="in"
              dir="auto"
              autoComplete="given-name"
              maxLength={200}
              value={form.given_name}
              onChange={(e) => set("given_name", e.target.value)}
              required
            />
          </label>
          <label className="field">
            <span>{t("signupFamilyName")}</span>
            <input
              className="in"
              dir="auto"
              autoComplete="family-name"
              maxLength={200}
              value={form.family_name}
              onChange={(e) => set("family_name", e.target.value)}
              required
            />
          </label>
        </div>
        <label className="field">
          <span>{t("signupEmail")}</span>
          <input
            className="in"
            dir="ltr"
            type="email"
            autoComplete="email"
            maxLength={254}
            value={form.email}
            onChange={(e) => set("email", e.target.value)}
            required
          />
        </label>
        {kind === "org" && (
          <label className="field">
            <span>{t("signupOrgName")}</span>
            <input
              className="in"
              dir="auto"
              autoComplete="organization"
              maxLength={100}
              value={form.org_name}
              onChange={(e) => set("org_name", e.target.value)}
              aria-invalid={conflict || undefined}
              required
            />
            {conflict && <small className="bad">{t("signupOrgTaken")}</small>}
          </label>
        )}
        <label className="check">
          <input
            type="checkbox"
            checked={form.accept_terms}
            onChange={(e) => set("accept_terms", e.target.checked)}
          />
          <span>
            {t("signupAcceptTerms")}{" "}
            <a className="lk" href={offered.terms_url ?? "#"} target="_blank" rel="noreferrer noopener">
              {t("signupTermsLink")}
            </a>
          </span>
        </label>
        <label className="check">
          <input
            type="checkbox"
            checked={form.accept_privacy}
            onChange={(e) => set("accept_privacy", e.target.checked)}
          />
          <span>
            {t("signupAcceptPrivacy")}{" "}
            <a className="lk" href={offered.privacy_url ?? "#"} target="_blank" rel="noreferrer noopener">
              {t("signupPrivacyLink")}
            </a>
          </span>
        </label>
        {offered.captcha && (
          <Captcha captcha={offered.captcha} onToken={setCaptchaToken} onError={setCaptchaError} />
        )}
        {captchaError && <p className="bad">{t("signupCaptchaFailed")}</p>}
        {!conflict && <ErrorNote error={send.error} />}
        <div className="row">
          <button className="btn pri" disabled={send.isPending || !ready}>
            {send.isPending
              ? t("signupChecking")
              : t(kind === "org" ? "signupCreateOrg" : "signupCreate")}
          </button>
          <button type="button" className="btn" onClick={onSignIn}>
            {t("signupHaveAccount")}
          </button>
        </div>
      </form>
    </Page>
  );
}
