// The interface's frame: who's signed in, which routes exist.
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { BrowserRouter, Link, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { ApiError, setSignedOutHandler } from "./lib/api";
import { finishSignIn, forgetSignInOrg, getTokens, loadConfig, rememberOrgFrom, signIn, signInOrg } from "./lib/auth";
import type { WebConfig } from "./lib/auth";
import { I18nProvider, useI18n } from "./lib/i18n";
import { SessionProvider, useSession } from "./lib/session";
import { Account } from "./pages/Account";
import { Audit } from "./pages/Audit";
import { CollabHome, CollabToolPage } from "./pages/Collab";
import { Connections } from "./pages/Connections";
import { Home } from "./pages/Home";
import { Members } from "./pages/Members";
import { Mail } from "./pages/Mail";
import { ModelKeys } from "./pages/ModelKeys";
import { RunNew } from "./pages/RunNew";
import { RunView } from "./pages/RunView";
import { Runs } from "./pages/Runs";
import { SwarmEdit } from "./pages/SwarmEdit";
import { Swarms } from "./pages/Swarms";
import { TeamView, Teams } from "./pages/Teams";
import { OrgSignIn } from "./pages/OrgSignIn";
import { SignUp, useSignupInfo } from "./pages/SignUp";
import { ToolPolicy } from "./pages/ToolPolicy";
import { Layout } from "./shell/Layout";
import { SystemAdmins } from "./system/Admins";
import { SystemOnly } from "./system/common";
import { SystemDeploymentPage } from "./system/Deployment";
import { SystemOrgsPage } from "./system/Orgs";
import { SystemIdentity } from "./system/Identity";
import { SystemIntegrations } from "./system/Integrations";
import { SystemMail } from "./system/Mail";
import { SystemMonitoring } from "./system/Monitoring";
import { SystemOverview } from "./system/Overview";
import { SystemWorkflows } from "./system/Workflows";
import "./system/system.css";

const BASE = import.meta.env.BASE_URL; // "/app/"

export function makeQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        // A 4xx won't change by asking again.
        retry: (count, error) => !(error instanceof ApiError && error.status < 500) && count < 2,
        refetchOnWindowFocus: false,
        staleTime: 5_000,
      },
    },
  });
}

/** A whole-page message: not set up, signing in, sign-in failed. */
function Centered({ children }: { children: ReactNode }) {
  return (
    <main className="center">
      <div className="panel">{children}</div>
    </main>
  );
}

function useConfig() {
  return useQuery({ queryKey: ["config"], queryFn: () => loadConfig(), staleTime: Infinity, retry: 1 });
}

function NotSetUp() {
  const { t } = useI18n();
  return (
    <Centered>
      <p>{t("notSetUp")}</p>
    </Centered>
  );
}

function usable(config: WebConfig | undefined): config is WebConfig {
  return Boolean(config && !config.error && config.client_id && config.authority);
}

/** /app/callback: Zitadel sends the browser back here with a code. */
function Callback() {
  const { t } = useI18n();
  const config = useConfig();
  const navigate = useNavigate();
  const location = useLocation();
  const [failed, setFailed] = useState<string | null>(null);
  const started = useRef(false);
  useEffect(() => {
    if (!usable(config.data) || started.current) return;
    started.current = true;
    finishSignIn(config.data, location.search)
      .then((returnTo) => navigate(returnTo.slice(BASE.length - 1) || "/", { replace: true }))
      .catch((error: unknown) => setFailed(error instanceof Error ? error.message : String(error)));
  }, [config.data, location.search, navigate]);
  if (config.isError || (config.data && !usable(config.data))) return <NotSetUp />;
  if (failed) {
    return (
      <Centered>
        <h1>{t("signInFailed")}</h1>
        <p className="muted ltr">{failed}</p>
        <div className="row">
          <button className="btn pri" onClick={() => usable(config.data) && signIn(config.data, BASE)}>
            {t("signInAgain")}
          </button>
          {signInOrg() && (
            <button
              className="btn"
              onClick={() => {
                forgetSignInOrg();
                if (usable(config.data)) void signIn(config.data, BASE);
              }}
            >
              {t("signInWithoutOrg")}
            </button>
          )}
        </div>
      </Centered>
    );
  }
  return (
    <Centered>
      <p role="status">{t("signingIn")}</p>
    </Centered>
  );
}

/** Everything else needs a signed-in user. Someone who isn't signed in
 * goes straight to sign-in, or, when sign-up is open, first sees a
 * welcome with both ways in (unless they came by an organization's
 * sign-in link). */
function SignedIn({ children }: { children: ReactNode }) {
  const { t } = useI18n();
  const config = useConfig();
  const signedIn = Boolean(getTokens());
  // A shared "sign in as your organization" link (/app/?org=<id>).
  rememberOrgFrom(window.location.search);
  const viaOrgLink = Boolean(signInOrg());
  const signup = useSignupInfoWhen(!signedIn && !viaOrgLink);
  const welcome = !signedIn && !viaOrgLink && Boolean(signup.data?.open);
  const waiting = !signedIn && !viaOrgLink && signup.isLoading;
  useEffect(() => {
    if (!usable(config.data)) return;
    const again = config.data;
    setSignedOutHandler(() => void signIn(again));
    if (!signedIn && !welcome && !waiting) void signIn(again);
  }, [config.data, signedIn, welcome, waiting]);
  if (config.isError || (config.data && !usable(config.data))) return <NotSetUp />;
  if (welcome && usable(config.data)) {
    const ready = config.data;
    return (
      <Centered>
        <h1>{t("welcomeTitle")}</h1>
        <p>{t("welcomeText")}</p>
        <div className="row center-row">
          <button className="btn pri" onClick={() => void signIn(ready)}>
            {t("signIn")}
          </button>
          <Link className="btn" to="/signup">
            {t("signupStart")}
          </Link>
        </div>
      </Centered>
    );
  }
  if (!signedIn || !config.data) {
    return (
      <Centered>
        <p role="status">{t("signingIn")}</p>
      </Centered>
    );
  }
  return <SessionProvider>{children}</SessionProvider>;
}

/** Sign-up's offer, asked only for someone not signed in. */
function useSignupInfoWhen(wanted: boolean) {
  const info = useSignupInfo(wanted);
  return wanted ? info : { data: undefined, isLoading: false };
}

/** /app/signup: needs no sign-in. */
function SignUpPage() {
  const config = useConfig();
  return <SignUp onSignIn={() => usable(config.data) && void signIn(config.data, BASE)} />;
}

/** The organization pages: an admin of an org space, else a plain note
 * (the API refuses anyway; this says why). */
export function OrgAdmin({ children }: { children: ReactNode }) {
  const { t } = useI18n();
  const session = useSession();
  if (session.loading) return null;
  if (session.isPersonal || !session.isAdmin) {
    return (
      <div className="wrap">
        <div className="note" role="status">
          <span className="grow">{t(session.isPersonal ? "orgOnlyPage" : "adminOnlyPage")}</span>
        </div>
      </div>
    );
  }
  return <>{children}</>;
}

export function NotFound() {
  const { t } = useI18n();
  return (
    <div className="wrap">
      <div className="empty">
        <h1>{t("notFound")}</h1>
        <p>
          <Link className="lk" to="/">
            {t("navHome")}
          </Link>
        </p>
      </div>
    </div>
  );
}

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/callback" element={<Callback />} />
      <Route path="/signup" element={<SignUpPage />} />
      <Route
        element={
          <SignedIn>
            <Layout />
          </SignedIn>
        }
      >
        <Route index element={<Home />} />
        <Route path="swarms" element={<Swarms />} />
        <Route path="swarms/new" element={<SwarmEdit />} />
        <Route path="swarms/:id" element={<SwarmEdit />} />
        <Route path="runs" element={<Runs />} />
        <Route path="runs/new" element={<RunNew />} />
        <Route path="runs/:id" element={<RunView />} />
        <Route path="keys" element={<ModelKeys />} />
        <Route path="connections" element={<Connections />} />
        <Route path="mail" element={<Mail />} />
        <Route path="collab" element={<CollabHome />} />
        <Route path="collab/:toolId" element={<CollabToolPage />} />
        <Route path="account" element={<Account />} />
        <Route path="teams" element={<Teams />} />
        <Route path="teams/:id" element={<TeamView />} />
        <Route path="members" element={<OrgAdmin><Members /></OrgAdmin>} />
        <Route path="sign-in" element={<OrgAdmin><OrgSignIn /></OrgAdmin>} />
        <Route path="policy" element={<OrgAdmin><ToolPolicy /></OrgAdmin>} />
        <Route path="audit" element={<OrgAdmin><Audit /></OrgAdmin>} />
        <Route path="system" element={<SystemOnly><SystemOverview /></SystemOnly>} />
        <Route path="system/orgs" element={<SystemOnly><SystemOrgsPage /></SystemOnly>} />
        <Route path="system/identity" element={<SystemOnly><SystemIdentity /></SystemOnly>} />
        <Route path="system/admins" element={<SystemOnly><SystemAdmins /></SystemOnly>} />
        <Route path="system/mail" element={<SystemOnly><SystemMail /></SystemOnly>} />
        <Route path="system/monitoring" element={<SystemOnly><SystemMonitoring /></SystemOnly>} />
        <Route path="system/workflows" element={<SystemOnly><SystemWorkflows /></SystemOnly>} />
        <Route path="system/integrations" element={<SystemOnly><SystemIntegrations /></SystemOnly>} />
        <Route path="system/deployment" element={<SystemOnly><SystemDeploymentPage /></SystemOnly>} />
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  );
}

export function App() {
  const [client] = useState(makeQueryClient);
  return (
    <QueryClientProvider client={client}>
      <I18nProvider>
        <BrowserRouter basename={BASE.replace(/\/$/, "")}>
          <AppRoutes />
        </BrowserRouter>
      </I18nProvider>
    </QueryClientProvider>
  );
}
