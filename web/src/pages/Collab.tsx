// The "Collaboration tools" area (app/api/routers/collab.py): every tool
// the person connected, in one place. /collab lists them; /collab/:tool
// is one tool's own screen, drawn to suit it (`layout`): a reader for
// documents (Confluence), a conversation for chat (Slack), a list with
// statuses for issues (Jira). Everything is the person's own account, as
// far as the permissions they gave it allow, and only on their click.
//
// Where the person is in a tool lives in the address (?c=collection,
// p=parent, q=search, k/i=open item), so Back and links work.
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties, FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { ApiError, api, streamEvents } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { Key, Lang } from "../lib/i18n";
import { RichText } from "../lib/richtext";
import { useSession } from "../lib/session";
import type {
  CollabAction,
  CollabCollection,
  CollabDetail,
  CollabItem,
  CollabResult,
  CollabTool,
  CollabUpdate,
  OrgCollabSettings,
  Pair,
} from "../lib/types";
import { Icon } from "../shell/icons";
import type { IconName } from "../shell/icons";
import { ReturnFromConnect } from "./Connections";
import { CopyValue } from "./Overlay";
import { Loading, PageHead } from "./common";
import "./collab.css";

export const pick = (lang: Lang, pair: Pair | null | undefined): string => (pair ? pair[lang === "he" ? 0 : 1] : "");

/** Each tool's own colour, for its mark. */
const BRAND: Record<string, string> = {
  confluence: "#1868db",
  jira: "#1868db",
  jsm: "#1868db",
  bitbucket: "#2b5bd7",
  slack: "#4a154b",
  outlook: "#0f6cbd",
  onedrive: "#0f6cbd",
  teams: "#5b5fc7",
  microsoft365: "#0f6cbd",
};

function initials(name: string): string {
  const words = name.replace(/[^\p{L}\p{N} ]/gu, " ").trim().split(/\s+/);
  return ((words[0]?.[0] ?? "?") + (words[1]?.[0] ?? "")).toUpperCase();
}

export function ToolMark({ tool, big }: { tool: Pick<CollabTool, "id" | "name">; big?: boolean }) {
  const style = { "--brand": BRAND[tool.id] ?? "var(--acc)" } as CSSProperties;
  return (
    <span className={`cmark${big ? " big" : ""}`} style={style} aria-hidden="true">
      {initials(tool.name)}
    </span>
  );
}

const FACTS: Record<string, Key> = {
  space: "factSpace",
  version: "factVersion",
  created_by: "factCreatedBy",
  updated_by: "factUpdatedBy",
  updated_at: "factUpdatedAt",
  created_at: "factCreatedAt",
  from: "factFrom",
  to: "factTo",
  status: "factStatus",
  assignee: "factAssignee",
  reporter: "factReporter",
  priority: "factPriority",
  project: "factProject",
  type: "factType",
  due: "factDue",
  size: "factSize",
  start: "factStart",
  end: "factEnd",
  location: "factLocation",
  repository: "factRepository",
  branch: "factBranch",
};
const DATE_FACTS = new Set(["updated_at", "created_at", "due", "start", "end"]);

function detailOf(error: unknown, fallback: string): string {
  if (error instanceof ApiError) return error.detail || fallback;
  return error instanceof Error ? error.message : fallback;
}

function Problem({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const { t } = useI18n();
  if (!error) return null;
  return (
    <div className="note bad" role="alert">
      <span className="grow">{detailOf(error, t("error"))}</span>
      {onRetry && (
        <button className="btn sm" onClick={onRetry}>
          {t("retry")}
        </button>
      )}
    </div>
  );
}

function useTools() {
  return useQuery({ queryKey: ["collab"], queryFn: () => api<{ tools: CollabTool[] }>("/v1/me/collab") });
}

/** Opens the person's own place in the tool, in a new tab. The tab is
 * opened at the click (a browser blocks one opened later) and sent on
 * once the address is known. */
function PersonalArea({ tool, primary }: { tool: CollabTool; primary?: boolean }) {
  const { t, lang } = useI18n();
  const [error, setError] = useState<unknown>(null);
  const open = async () => {
    setError(null);
    const tab = window.open("", "_blank");
    try {
      const { url } = await api<{ url: string }>(`/v1/me/collab/${tool.id}/home`);
      if (tab) {
        tab.opener = null;
        tab.location.href = url;
      } else {
        window.location.assign(url);
      }
    } catch (e) {
      tab?.close();
      setError(e);
    }
  };
  return (
    <>
      <button className={`btn${primary ? " pri" : ""}`} onClick={open}>
        <Icon name="external" />
        {pick(lang, tool.home_label) || t("collabOpen")}
      </button>
      {error ? <span className="cerr" role="alert">{detailOf(error, t("error"))}</span> : null}
    </>
  );
}

function useConnect(tool: CollabTool) {
  return useMutation({
    mutationFn: () =>
      api<{ authorize_url: string }>(`/v1/me/integrations/${tool.provider}/connect`, {
        body: { redirect_after: `${location.origin}${import.meta.env.BASE_URL}collab` },
      }),
    onSuccess: (started) => window.location.assign(started.authorize_url),
  });
}

function LiveBadge({ tool }: { tool: CollabTool }) {
  const { t } = useI18n();
  if (!tool.live) return null;
  return <span className="badge mut">{t(tool.live === "push" ? "collabLivePush" : "collabLivePoll")}</span>;
}

/** Scopes to tick when making an Atlassian API token for each tool. */
const TOKEN_SCOPES: Record<string, string> = {
  confluence:
    "read:space:confluence read:page:confluence write:page:confluence read:comment:confluence write:comment:confluence read:user:confluence search:confluence",
  jira: "read:jira-work write:jira-work read:jira-user",
};

/** Connect with the person's own Atlassian API token: for when no
 * Atlassian app is set up, or they'd rather not use it. */
function TokenConnect({ tool, onDone }: { tool: CollabTool; onDone: () => void }) {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const [site, setSite] = useState("");
  const [email, setEmail] = useState("");
  const [token, setToken] = useState("");
  const save = useMutation({
    mutationFn: () =>
      api(`/v1/me/integrations/${tool.provider}/token`, {
        body: { site: site.trim(), email: email.trim(), api_token: token },
      }),
    onSuccess: () => {
      setToken("");
      void queryClient.invalidateQueries({ queryKey: ["collab"] });
      void queryClient.invalidateQueries({ queryKey: ["integrations"] });
      onDone();
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };
  const id = `ctok-${tool.id}`;
  return (
    <form className="ctoken" onSubmit={submit} aria-label={t("collabTokenTitle")}>
      <p className="muted small">{t("collabTokenHint")}</p>
      <ol className="small">
        <li>
          <a className="lk" href="https://id.atlassian.com/manage-profile/security/api-tokens" target="_blank" rel="noreferrer">
            {t("collabTokenStep1")} ↗
          </a>
        </li>
        <li>
          {t("collabTokenStep2", { name: tool.name })}
          {TOKEN_SCOPES[tool.id] ? <CopyValue value={TOKEN_SCOPES[tool.id]} /> : null}
        </li>
        <li>{t("collabTokenStep3")}</li>
      </ol>
      <div className="f2">
        <div className="field">
          <label className="l" htmlFor={`${id}-site`}>
            {t("collabTokenSite")}
          </label>
          <input id={`${id}-site`} className="in ltr" dir="ltr" required placeholder="acme.atlassian.net" value={site} onChange={(e) => setSite(e.target.value)} />
        </div>
        <div className="field">
          <label className="l" htmlFor={`${id}-email`}>
            {t("collabTokenEmail")}
          </label>
          <input id={`${id}-email`} className="in ltr" dir="ltr" type="email" required autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} />
        </div>
      </div>
      <div className="field">
        <label className="l" htmlFor={`${id}-token`}>
          {t("collabTokenToken")}
        </label>
        <input id={`${id}-token`} className="in ltr" dir="ltr" type="password" required autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} />
      </div>
      <Problem error={save.error} />
      <div className="row">
        <button className="btn pri" type="submit" disabled={save.isPending}>
          {t("collabTokenConnect")}
        </button>
        <button className="btn" type="button" onClick={onDone}>
          {t("cancel")}
        </button>
      </div>
    </form>
  );
}

function ToolCard({ tool }: { tool: CollabTool }) {
  const { t, relative } = useI18n();
  const session = useSession();
  const connect = useConnect(tool);
  const [tokenForm, setTokenForm] = useState(false);
  return (
    <article className="ccard">
      <header>
        <ToolMark tool={tool} big />
        <div className="grow">
          <h2>{tool.name}</h2>
          <small>{tool.vendor}</small>
        </div>
        {tool.connected ? <span className="badge ok">{t("collabConnectedTools")}</span> : null}
      </header>
      {tool.org_blocked ? <p className="note">{t("collabOrgOff")}</p> : null}
      {tool.site_blocked ? <p className="note">{t("collabSiteOff")}</p> : null}
      {!tool.connected && tool.unavailable_reason ? (
        <p className="note" role="status">
          <span>{t("collabNotOnConnection")}</span>{" "}
          <span dir="auto">{tool.unavailable_reason}</span>
        </p>
      ) : null}
      {tool.connected && tool.not_granted.length > 0 ? <p className="note">{t("collabNotGranted")}</p> : null}
      <p className="muted small">
        {tool.connected
          ? t("collabConnectedAs", { name: tool.account_name ?? "" })
          : tool.configured
            ? t("collabNotConnected")
            : t("collabNotSetUp")}
        {tool.connected && tool.last_synced_at ? ` · ${t("collabSyncedAt", { when: relative(tool.last_synced_at) })}` : ""}
      </p>
      <div className="chips">
        {tool.collections
          .filter((c) => !c.hidden)
          .map((c) => (
            <CollectionChip key={c.id} collection={c} />
          ))}
        <LiveBadge tool={tool} />
      </div>
      <Problem error={connect.error} />
      {tokenForm && !tool.org_blocked ? <TokenConnect tool={tool} onDone={() => setTokenForm(false)} /> : null}
      <footer className="row">
        {tool.org_blocked ? null : tool.connected ? (
          <>
            <Link className="btn pri" to={`/collab/${tool.id}`}>
              {t("collabOpen")}
            </Link>
            <PersonalArea tool={tool} />
          </>
        ) : tool.configured ? (
          <>
            <button className="btn pri" disabled={connect.isPending} onClick={() => connect.mutate()}>
              {tool.unavailable_reason ? t("collabReconnect") : t("collabConnect")}
            </button>
            {tool.token_connect && !tokenForm ? (
              <button className="btn" onClick={() => setTokenForm(true)}>
                {t("collabTokenOpen")}
              </button>
            ) : null}
          </>
        ) : tool.token_connect ? (
          !tokenForm && (
            <button className="btn pri" onClick={() => setTokenForm(true)}>
              {t("collabTokenOpen")}
            </button>
          )
        ) : session.me?.system_admin ? (
          <Link className="btn" to="/system/integrations">
            {t("collabNotSetUpAdmin")}
          </Link>
        ) : (
          <span className="muted small">{t("collabNotSetUpAsk")}</span>
        )}
      </footer>
    </article>
  );
}

function CollectionChip({ collection }: { collection: CollabCollection }) {
  const { lang } = useI18n();
  return <span className="chip">{pick(lang, collection.label)}</span>;
}

/** For an org admin: which tools members may use here, and the org's own
 * Atlassian sites (app/api/routers/org_collab.py). */
function OrgSettings() {
  const { t, relative } = useI18n();
  const client = useQueryClient();
  const settings = useQuery({ queryKey: ["org-collab"], queryFn: () => api<OrgCollabSettings>("/v1/org/collab-settings") });
  const [off, setOff] = useState<string[] | null>(null);
  const [sites, setSites] = useState<string | null>(null);
  const [tenant, setTenant] = useState<string | null>(null);
  const [msId, setMsId] = useState<string | null>(null);
  const [msSecret, setMsSecret] = useState("");
  const save = useMutation({
    mutationFn: (body: Record<string, unknown>) => api<OrgCollabSettings>("/v1/org/collab-settings", { method: "PUT", body }),
    onSuccess: (data) => {
      client.setQueryData(["org-collab"], data);
      void client.invalidateQueries({ queryKey: ["collab"] });
      setOff(null);
      setSites(null);
      setTenant(null);
      setMsId(null);
      setMsSecret("");
    },
  });
  if (settings.isLoading) return null;
  if (!settings.data) return <Problem error={settings.error} />;
  const data = settings.data;
  const disabled = off ?? data.disabled_tools;
  const siteText = sites ?? data.atlassian_sites.join("\n");
  const tenantValue = tenant ?? data.microsoft_tenant ?? "";
  const msIdValue = msId ?? data.microsoft_client_id ?? "";
  return (
    <section className="panel corg" aria-labelledby="corg-title">
      <h2 id="corg-title">{t("collabOrgTitle")}</h2>
      <p className="muted small">{t("collabOrgSub")}</p>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate({
            disabled_tools: disabled,
            atlassian_sites: siteText.split(/\s+/).filter(Boolean),
            microsoft_tenant: tenantValue.trim() || null,
            microsoft_client_id: msIdValue.trim() || null,
            ...(msSecret.trim() ? { microsoft_client_secret: msSecret.trim() } : !msIdValue.trim() ? { microsoft_client_secret: "" } : {}),
          });
        }}
      >
        <fieldset className="field">
          <legend className="l">{t("collabOrgAllowed")}</legend>
          <div className="chips">
            {data.tools.map((tool) => (
              <label key={tool.id} className="chip">
                <input
                  type="checkbox"
                  checked={!disabled.includes(tool.id)}
                  onChange={(e) =>
                    setOff(e.target.checked ? disabled.filter((x) => x !== tool.id) : [...disabled, tool.id])
                  }
                />
                {tool.name}
              </label>
            ))}
          </div>
        </fieldset>
        <div className="field">
          <label className="l" htmlFor="corg-sites">
            {t("collabOrgSites")}
          </label>
          <textarea id="corg-sites" className="in ltr" dir="ltr" rows={2} value={siteText} onChange={(e) => setSites(e.target.value)} />
          <p className="hint">{t("collabOrgSitesHint")}</p>
        </div>
        <fieldset className="field cms">
          <legend className="l">{t("collabMsTitle")}</legend>
          <p className="muted small">{t("collabMsSub")}</p>
          <div className="f2">
            <div className="field">
              <label className="l" htmlFor="corg-tenant">
                {t("collabMsTenant")}
              </label>
              <input id="corg-tenant" className="in ltr" dir="ltr" placeholder="acme.onmicrosoft.com" value={tenantValue} onChange={(e) => setTenant(e.target.value)} />
            </div>
          </div>
          {data.microsoft_admin_consent_url && (
            <div className="row">
              <a className="btn" href={data.microsoft_admin_consent_url} target="_blank" rel="noreferrer">
                <Icon name="external" />
                {t("collabMsConsent")}
              </a>
              <span className="hint">{t("collabMsConsentHint")}</span>
            </div>
          )}
          <details>
            <summary>{t("collabMsOwnApp")}</summary>
            <p className="hint">{t("collabMsOwnAppHint")}</p>
            <CopyValue value={data.microsoft_setup_script} block />
            <div className="f2">
              <div className="field">
                <label className="l" htmlFor="corg-ms-id">
                  Client ID
                </label>
                <input id="corg-ms-id" className="in ltr" dir="ltr" autoComplete="off" value={msIdValue} onChange={(e) => setMsId(e.target.value)} />
              </div>
              <div className="field">
                <label className="l" htmlFor="corg-ms-secret">
                  Client secret
                </label>
                <input id="corg-ms-secret" className="in ltr" dir="ltr" type="password" autoComplete="new-password" value={msSecret} onChange={(e) => setMsSecret(e.target.value)} />
                {data.has_microsoft_secret && <p className="hint">{t("collabMsSecretKept")}</p>}
              </div>
            </div>
          </details>
        </fieldset>
        <Problem error={save.error} />
        <div className="row">
          <button className="btn pri" disabled={save.isPending}>
            {t("collabOrgSave")}
          </button>
          {save.isSuccess && <span role="status">{t("collabOrgSaved")}</span>}
          {data.updated_at && <small className="muted">{relative(data.updated_at)}</small>}
        </div>
      </form>
    </section>
  );
}

/** Microsoft sends an org's admin back here after the admin consent
 * (`admin_consent=True`), or with an error. */
function ConsentReturn() {
  const { t } = useI18n();
  const [params, setParams] = useSearchParams();
  if (!params.has("admin_consent") && !(params.has("error") && params.get("state") === "admin-consent")) return null;
  const ok = params.get("admin_consent") === "True";
  return (
    <div className={`note ${ok ? "good" : "bad"}`} role="status">
      <span className="grow">{ok ? t("collabMsConsentDone") : t("collabMsConsentFailed", { error: params.get("error_description") ?? params.get("error") ?? "" })}</span>
      <button className="btn sm" onClick={() => setParams({}, { replace: true })}>
        {t("close")}
      </button>
    </div>
  );
}

export function CollabHome() {
  const { t } = useI18n();
  const session = useSession();
  const tools = useTools();
  const all = tools.data?.tools ?? [];
  const connected = all.filter((tool) => tool.connected);
  const available = all.filter((tool) => !tool.connected && tool.configured);
  const missing = all.filter((tool) => !tool.connected && !tool.configured);
  return (
    <div className="wrap">
      <PageHead title={t("collabTitle")} sub={t("collabSub")}>
        <Link className="btn" to="/connections">
          {t("collabManage")}
        </Link>
      </PageHead>
      <ReturnFromConnect />
      <ConsentReturn />
      {tools.isLoading && <Loading />}
      <Problem error={tools.error} onRetry={() => tools.refetch()} />
      {tools.data && !connected.length && <p className="note">{t("collabNoneConnected")}</p>}
      {[
        ["collabConnectedTools", connected],
        ["collabMoreTools", available],
        ["collabUnavailable", missing],
      ].map(([label, list]) =>
        (list as CollabTool[]).length ? (
          <section key={label as string} className="csec" aria-labelledby={`sec-${label}`}>
            <h2 id={`sec-${label}`} className="csec-h">
              {t(label as Key)}
            </h2>
            <div className="cgrid">
              {(list as CollabTool[]).map((tool) => (
                <ToolCard key={tool.id} tool={tool} />
              ))}
            </div>
          </section>
        ) : null,
      )}
      {session.isAdmin && !session.isPersonal && <OrgSettings />}
    </div>
  );
}

// --- one tool's screen ------------------------------------------------------------

const COLLECTION_ICON: Record<string, IconName> = {
  list: "list",
  clock: "clock",
  building: "building",
  search: "search",
  user: "user",
  inbox: "inbox",
  folder: "folder",
  calendar: "calendar",
  code: "code",
  ticket: "ticket",
  chat: "chat",
  book: "book",
};

interface Place {
  collection: string;
  parent: string | null;
  parentName: string | null;
  /** The collection an opened item came from (a space came from Spaces). */
  from: string | null;
  q: string;
  kind: string | null;
  id: string | null;
  action: string | null;
}

function usePlace(tool: CollabTool | undefined): [Place, (next: Partial<Place>) => void] {
  const [params, setParams] = useSearchParams();
  const first = tool?.collections.find((c) => !c.hidden)?.id ?? "updates";
  const place: Place = {
    collection: params.get("c") ?? first,
    parent: params.get("p"),
    parentName: params.get("pn"),
    from: params.get("f"),
    q: params.get("q") ?? "",
    kind: params.get("k"),
    id: params.get("i"),
    action: params.get("a"),
  };
  const go = useCallback(
    (next: Partial<Place>) => {
      const merged = { ...place, ...next };
      const out: Record<string, string> = { c: merged.collection };
      if (merged.parent) out.p = merged.parent;
      if (merged.parentName) out.pn = merged.parentName;
      if (merged.from && merged.parent) out.f = merged.from;
      if (merged.q) out.q = merged.q;
      if (merged.kind && merged.id) {
        out.k = merged.kind;
        out.i = merged.id;
      }
      if (merged.action) out.a = merged.action;
      setParams(out);
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [params, setParams, first],
  );
  return [place, go];
}

type LiveState = "live" | "connecting" | "off";

/** The person's updates as they arrive (GET /v1/me/collab/stream),
 * reconnecting after a dropped line. */
function useLiveUpdates(onUpdate: (update: CollabUpdate) => void): LiveState {
  const [state, setState] = useState<LiveState>("connecting");
  const handler = useRef(onUpdate);
  handler.current = onUpdate;
  useEffect(() => {
    const controller = new AbortController();
    let wait = 2000;
    let stopped = false;
    const run = async () => {
      while (!stopped) {
        setState("connecting");
        try {
          await streamEvents(
            "/v1/me/collab/stream",
            (message) => {
              if (message.event === "ready") {
                setState("live");
                wait = 2000;
              } else if (message.event === "update") {
                handler.current(JSON.parse(message.data) as CollabUpdate);
              }
            },
            controller.signal,
          );
        } catch (error) {
          if (controller.signal.aborted) return;
          if (error instanceof ApiError && error.status === 401) {
            setState("off");
            return;
          }
        }
        if (stopped) return;
        setState("connecting");
        await new Promise((resolve) => setTimeout(resolve, wait));
        wait = Math.min(wait * 2, 60_000);
      }
    };
    void run();
    return () => {
      stopped = true;
      controller.abort();
    };
  }, []);
  return state;
}

function ItemRow({ item, active, onOpen }: { item: CollabItem; active: boolean; onOpen: () => void }) {
  const { relative, t } = useI18n();
  return (
    <li>
      <button className={`citem${active ? " on" : ""}`} aria-current={active || undefined} onClick={onOpen}>
        <span className="grow">
          <span className="ct">
            {item.unread && <span className="dot" aria-hidden="true" />}
            {item.title || "—"}
          </span>
          {(item.subtitle || item.author) && (
            <small>{[item.author, item.subtitle].filter(Boolean).join(" · ")}</small>
          )}
        </span>
        <span className="cmeta">
          {item.status && (
            <span className={`badge ${toneClass(item.status_tone)}`}>
              {item.status === "private" ? t("collabPrivate") : item.status}
            </span>
          )}
          {item.updated_at && <small>{relative(item.updated_at)}</small>}
          {item.opens && <Icon name="chevron" />}
        </span>
      </button>
    </li>
  );
}

function toneClass(tone: string | null): string {
  if (tone === "good") return "ok";
  if (tone === "warn") return "part";
  if (tone === "info") return "info";
  if (tone === "bad") return "need";
  return "mut";
}

function ItemList({
  tool,
  collection,
  place,
  go,
}: {
  tool: CollabTool;
  collection: CollabCollection;
  place: Place;
  go: (next: Partial<Place>) => void;
}) {
  const { t, lang } = useI18n();
  const [text, setText] = useState(place.q);
  useEffect(() => setText(place.q), [place.q, collection.id]);
  useEffect(() => {
    if (text === place.q) return;
    const timer = setTimeout(() => go({ q: text.trim(), kind: null, id: null }), 350);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text]);
  const waiting = collection.needs_query && !place.q;
  const items = useInfiniteQuery({
    queryKey: ["collab-items", tool.id, collection.id, place.parent, place.q],
    enabled: !waiting,
    initialPageParam: "",
    queryFn: ({ pageParam }) => {
      const query = new URLSearchParams({ collection: collection.id });
      if (place.parent) query.set("parent", place.parent);
      if (place.q) query.set("q", place.q);
      if (pageParam) query.set("cursor", pageParam);
      return api<{ items: CollabItem[]; next_cursor: string | null }>(`/v1/me/collab/${tool.id}/items?${query}`);
    },
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const actions = tool.actions.filter((a) => a.on === "collection" && a.applies_to.includes(collection.id));
  const list = items.data?.pages.flatMap((page) => page.items) ?? [];
  const parentCollection = place.from ? tool.collections.find((c) => c.id === place.from) : undefined;
  return (
    <section className="clist" aria-label={pick(lang, collection.label)}>
      <header>
        {place.parent && parentCollection ? (
          <button className="lk crumbb" onClick={() => go({ collection: parentCollection.id, parent: null, parentName: null, q: "", kind: null, id: null })}>
            ‹ {pick(lang, parentCollection.label)}
          </button>
        ) : null}
        <div className="row">
          <h2 className="grow">{place.parentName || pick(lang, collection.label)}</h2>
          {actions.map((action) => (
            <button key={action.id} className="btn sm pri" onClick={() => go({ action: action.id, kind: null, id: null })}>
              <Icon name="plus" />
              {pick(lang, action.label)}
            </button>
          ))}
        </div>
        {(collection.searchable || collection.id === "channels" || collection.id === "dms") && (
          <label className="csearch">
            <Icon name="search" />
            <input
              type="search"
              value={text}
              placeholder={t("collabSearch", { name: tool.name })}
              aria-label={t("collabSearch", { name: tool.name })}
              onChange={(e) => setText(e.target.value)}
            />
          </label>
        )}
      </header>
      {waiting ? (
        <p className="cempty">{t("collabSearchPrompt")}</p>
      ) : items.isLoading ? (
        <Loading />
      ) : items.error ? (
        <Problem error={items.error} onRetry={() => items.refetch()} />
      ) : !list.length ? (
        <p className="cempty">{t("collabEmpty")}</p>
      ) : (
        <ul className="citems">
          {list.map((item) => (
            <ItemRow
              key={`${item.kind}:${item.id}`}
              item={item}
              active={place.kind === item.kind && place.id === item.id}
              onOpen={() =>
                item.opens
                  ? go({ collection: item.opens, parent: item.id, parentName: item.title, from: collection.id, q: "", kind: null, id: null, action: null })
                  : go({ kind: item.kind, id: item.id, action: null })
              }
            />
          ))}
        </ul>
      )}
      {items.hasNextPage && (
        <button className="btn sm cmore" disabled={items.isFetchingNextPage} onClick={() => items.fetchNextPage()}>
          {t("collabMore")}
        </button>
      )}
    </section>
  );
}

function OptionsFrom({ tool, collection, parent, value, onChange, required, label }: {
  tool: CollabTool;
  collection: string;
  parent?: string | null;
  value: string;
  onChange: (value: string) => void;
  required: boolean;
  label: string;
}) {
  const { t } = useI18n();
  const options = useQuery({
    queryKey: ["collab-options", tool.id, collection, parent ?? null],
    queryFn: () => {
      const query = new URLSearchParams({ collection });
      if (parent) query.set("parent", parent);
      return api<{ items: CollabItem[] }>(`/v1/me/collab/${tool.id}/items?${query}`);
    },
  });
  return (
    <select className="in" value={value} required={required} aria-label={label} onChange={(e) => onChange(e.target.value)}>
      <option value="">{options.isLoading ? t("loading") : t("collabChoose")}</option>
      {(options.data?.items ?? []).map((item) => (
        <option key={item.id} value={item.id}>
          {item.title}
        </option>
      ))}
    </select>
  );
}

/** The form's values as the API takes them: a date and time typed in the
 * person's own time zone goes as an exact moment (UTC). */
export function toSend(action: CollabAction, values: Record<string, string>): Record<string, string> {
  const out = { ...values };
  for (const field of action.fields) {
    if (field.kind === "datetime" && out[field.name]) {
      const moment = new Date(out[field.name]);
      if (!Number.isNaN(moment.getTime())) out[field.name] = moment.toISOString();
    }
  }
  return out;
}

/** One action's form: a new page, a comment, a message. */
function ActionForm({
  tool,
  action,
  target,
  parent,
  parentName,
  compact,
  onDone,
  onCancel,
}: {
  tool: CollabTool;
  action: CollabAction;
  target: string | null;
  parent?: string | null;
  parentName?: string | null;
  compact?: boolean;
  onDone: (result: CollabResult) => void;
  onCancel?: () => void;
}) {
  const { t, lang } = useI18n();
  const fields = action.fields.filter((f) => !(f.from_parent && parent));
  const [values, setValues] = useState<Record<string, string>>({});
  const run = useMutation({
    mutationFn: () =>
      api<CollabResult>(`/v1/me/collab/${tool.id}/actions/${action.id}`, {
        body: { target: target ?? parent ?? null, values: toSend(action, values) },
      }),
    onSuccess: (result) => {
      setValues({});
      onDone(result);
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (action.confirm && !window.confirm(pick(lang, action.confirm))) return;
    run.mutate();
  };
  const set = (name: string, value: string) => setValues((v) => ({ ...v, [name]: value }));
  if (compact) {
    const field = fields[0];
    return (
      <form className="ccompose" onSubmit={submit}>
        <textarea
          className="in"
          rows={2}
          required
          value={values[field.name] ?? ""}
          placeholder={t("collabWriteHere")}
          aria-label={pick(lang, field.label)}
          onChange={(e) => set(field.name, e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
              e.preventDefault();
              e.currentTarget.form?.requestSubmit();
            }
          }}
        />
        <button className="btn pri" disabled={run.isPending || !(values[field.name] ?? "").trim()} aria-label={pick(lang, action.label)}>
          <Icon name="send" />
          {run.isPending ? t("collabSending") : t("collabSend")}
        </button>
        <Problem error={run.error} />
      </form>
    );
  }
  return (
    <form className="cform" onSubmit={submit}>
      <h3>{pick(lang, action.label)}</h3>
      {parent && parentName && action.fields.some((f) => f.from_parent) ? (
        <p className="muted small">{parentName}</p>
      ) : null}
      {fields.map((field) => {
        const label = pick(lang, field.label);
        const value = values[field.name] ?? "";
        return (
          <div className="field" key={field.name}>
            <label className="l" htmlFor={`cf-${field.name}`}>
              {label}
            </label>
            {field.kind === "textarea" ? (
              <textarea id={`cf-${field.name}`} className="in" rows={8} required={field.required} value={value} onChange={(e) => set(field.name, e.target.value)} />
            ) : field.kind === "select" && field.options_from ? (
              <OptionsFrom
                tool={tool}
                collection={field.options_from}
                parent={field.options_for_target ? target : null}
                value={value}
                onChange={(v) => set(field.name, v)}
                required={field.required}
                label={label}
              />
            ) : field.kind === "select" ? (
              <select id={`cf-${field.name}`} className="in" required={field.required} value={value} onChange={(e) => set(field.name, e.target.value)}>
                <option value="">{t("collabChoose")}</option>
                {field.options.map(([v, l]) => (
                  <option key={v} value={v}>
                    {pick(lang, l)}
                  </option>
                ))}
              </select>
            ) : field.kind === "datetime" ? (
              <input id={`cf-${field.name}`} className="in" type="datetime-local" required={field.required} value={value} onChange={(e) => set(field.name, e.target.value)} />
            ) : (
              <input id={`cf-${field.name}`} className="in" required={field.required} value={value} onChange={(e) => set(field.name, e.target.value)} />
            )}
          </div>
        );
      })}
      <Problem error={run.error} />
      <div className="row">
        <button className="btn pri" disabled={run.isPending}>
          {run.isPending ? t("collabSending") : pick(lang, action.label)}
        </button>
        {onCancel && (
          <button type="button" className="btn" onClick={onCancel}>
            {t("cancel")}
          </button>
        )}
      </div>
    </form>
  );
}

/** An action with nothing to fill in (assign to me, approve): one press. */
function QuickAction({ tool, action, target, onDone }: { tool: CollabTool; action: CollabAction; target: string; onDone: (result: CollabResult) => void }) {
  const { t, lang } = useI18n();
  const run = useMutation({
    mutationFn: () => api<CollabResult>(`/v1/me/collab/${tool.id}/actions/${action.id}`, { body: { target, values: {} } }),
    onSuccess: onDone,
  });
  return (
    <>
      <button
        className="btn sm"
        disabled={run.isPending}
        onClick={() => (!action.confirm || window.confirm(pick(lang, action.confirm))) && run.mutate()}
      >
        {run.isPending ? t("collabSending") : pick(lang, action.label)}
      </button>
      {run.error ? <span className="cerr" role="alert">{detailOf(run.error, t("error"))}</span> : null}
    </>
  );
}

function Facts({ facts }: { facts: CollabDetail["facts"] }) {
  const { t, dateTime } = useI18n();
  if (!facts.length) return null;
  return (
    <dl className="cfacts">
      {facts.map((fact) => (
        <div key={fact.key}>
          <dt>{FACTS[fact.key] ? t(FACTS[fact.key]) : fact.key}</dt>
          <dd>{DATE_FACTS.has(fact.key) && !Number.isNaN(Date.parse(fact.value)) ? dateTime(fact.value) : fact.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function Reader({
  tool,
  place,
  go,
  notice,
  setNotice,
}: {
  tool: CollabTool;
  place: Place;
  go: (next: Partial<Place>) => void;
  notice: string | null;
  setNotice: (text: string | null) => void;
}) {
  const { t, lang, dateTime } = useI18n();
  const client = useQueryClient();
  const [open, setOpen] = useState<string | null>(null);
  const kind = place.kind;
  const id = place.id;
  const detail = useQuery({
    queryKey: ["collab-item", tool.id, kind, id],
    enabled: Boolean(kind && id),
    queryFn: () => api<CollabDetail>(`/v1/me/collab/${tool.id}/item?kind=${encodeURIComponent(kind!)}&id=${encodeURIComponent(id!)}`),
  });
  useEffect(() => setOpen(null), [kind, id]);
  const done = (result: CollabResult) => {
    setNotice(pick(lang, result.message));
    setOpen(null);
    client.invalidateQueries({ queryKey: ["collab-item", tool.id] });
    client.invalidateQueries({ queryKey: ["collab-items", tool.id] });
    if (result.item_id && result.item_kind) go({ kind: result.item_kind, id: result.item_id, action: null });
    else go({ action: null });
  };
  const collectionAction = place.action ? tool.actions.find((a) => a.id === place.action && a.on === "collection") : undefined;
  if (collectionAction) {
    return (
      <section className="creader">
        <ActionForm
          tool={tool}
          action={collectionAction}
          target={null}
          parent={place.parent}
          parentName={place.parentName}
          onDone={done}
          onCancel={() => go({ action: null })}
        />
      </section>
    );
  }
  if (!kind || !id) {
    return (
      <section className="creader cblank">
        {notice ? <p className="note good" role="status">{notice}</p> : null}
        <Icon name={tool.layout === "chat" ? "chat" : "book"} />
        <p>{t("collabPick")}</p>
      </section>
    );
  }
  const actions = tool.actions.filter((a) => a.on === "item" && a.applies_to.includes(kind));
  const chat = tool.layout === "chat";
  const item = detail.data;
  // In a chat the first item action (send, reply) is the composer itself.
  const composer = chat ? actions[0] : undefined;
  const others = composer ? actions.slice(1) : actions;
  return (
    <section className={`creader${chat ? " chat" : ""}`} aria-live="polite">
      <button className="lk cback" onClick={() => go({ kind: null, id: null })}>
        ‹ {t("collabBack")}
      </button>
      {notice ? (
        <p className="note good" role="status">
          <span className="grow">{notice}</span>
          <button className="btn sm" onClick={() => setNotice(null)}>
            {t("close")}
          </button>
        </p>
      ) : null}
      {detail.isLoading ? (
        <Loading />
      ) : detail.error ? (
        <Problem error={detail.error} onRetry={() => detail.refetch()} />
      ) : item ? (
        <>
          <header className="chead">
            <div className="grow">
              <h2>{item.title || "—"}</h2>
              {item.status && <span className={`badge ${toneClass(item.status_tone)}`}>{item.status}</span>}
            </div>
            <div className="row">
              {others.map((action) =>
                action.fields.length === 0 ? (
                  <QuickAction key={action.id} tool={tool} action={action} target={item.id} onDone={done} />
                ) : (
                  <button key={action.id} className={`btn sm${open === action.id ? " pri" : ""}`} aria-pressed={open === action.id} onClick={() => setOpen(open === action.id ? null : action.id)}>
                    {pick(lang, action.label)}
                  </button>
                ),
              )}
              {item.url && (
                <a className="btn sm" href={item.url} target="_blank" rel="noopener noreferrer">
                  <Icon name="external" />
                  {t("collabOpenIn", { name: tool.name })}
                </a>
              )}
            </div>
          </header>
          <Facts facts={item.facts} />
          {open &&
            others
              .filter((a) => a.id === open)
              .map((action) => (
                <ActionForm key={action.id} tool={tool} action={action} target={item.id} onDone={done} onCancel={() => setOpen(null)} />
              ))}
          {item.body ? (
            <article className="cbody">
              <RichText text={item.body} fallback={lang === "he" ? "rtl" : "ltr"} />
            </article>
          ) : null}
          {chat ? (
            <ol className="cmsgs">
              {item.comments.length ? (
                item.comments.map((c, i) => (
                  <li key={c.id ?? i} className="cmsg">
                    <span className="av" aria-hidden="true">
                      {initials(c.author || "?")}
                    </span>
                    <div>
                      <div className="cwho">
                        <strong>{c.author}</strong>
                        {c.at && <small>{dateTime(c.at)}</small>}
                      </div>
                      <RichText text={c.body} fallback={lang === "he" ? "rtl" : "ltr"} />
                    </div>
                  </li>
                ))
              ) : (
                <li className="cempty">{t("collabNoMessages")}</li>
              )}
            </ol>
          ) : (
            <section className="ccomments" aria-label={t("collabComments", { n: item.comments.length })}>
              <h3>{t("collabComments", { n: item.comments.length })}</h3>
              {item.comments.length ? (
                item.comments.map((c, i) => (
                  <div key={c.id ?? i} className="cmsg">
                    <span className="av" aria-hidden="true">
                      {initials(c.author || "?")}
                    </span>
                    <div>
                      <div className="cwho">
                        <strong>{c.author}</strong>
                        {c.at && <small>{dateTime(c.at)}</small>}
                      </div>
                      <RichText text={c.body} fallback={lang === "he" ? "rtl" : "ltr"} />
                    </div>
                  </div>
                ))
              ) : (
                <p className="muted small">{t("collabNoComments")}</p>
              )}
            </section>
          )}
          {composer && <ActionForm tool={tool} action={composer} target={item.id} compact onDone={done} />}
        </>
      ) : null}
    </section>
  );
}

function Updates({
  tool,
  updates,
  onOpen,
}: {
  tool: CollabTool;
  updates: CollabUpdate[];
  onOpen: (update: CollabUpdate) => void;
}) {
  const { t, relative } = useI18n();
  return (
    <section className="clist" aria-label={t("collabUpdates")}>
      <header>
        <h2>{t("collabUpdates")}</h2>
        <p className="muted small">{t(tool.live === "push" ? "collabLivePush" : "collabLivePoll")}</p>
      </header>
      {!updates.length ? (
        <p className="cempty">{t("collabNoUpdates")}</p>
      ) : (
        <ul className="citems">
          {updates.map((u) => (
            <li key={u.id}>
              <button className="citem" disabled={!u.open} onClick={() => onOpen(u)}>
                <span className="grow">
                  <span className="ct">{u.summary}</span>
                </span>
                <span className="cmeta">
                  <small>{relative(u.occurred_at ?? u.received_at)}</small>
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function CollabToolPage() {
  const { toolId } = useParams();
  const { t, lang } = useI18n();
  const navigate = useNavigate();
  const client = useQueryClient();
  const tools = useTools();
  const tool = tools.data?.tools.find((x) => x.id === toolId);
  const [place, go] = usePlace(tool);
  const [notice, setNotice] = useState<string | null>(null);
  const [fresh, setFresh] = useState(0);
  const connect = useMutation({
    mutationFn: () =>
      api<{ authorize_url: string }>(`/v1/me/integrations/${tool?.provider}/connect`, {
        body: { redirect_after: `${location.origin}${import.meta.env.BASE_URL}collab` },
      }),
    onSuccess: (started) => window.location.assign(started.authorize_url),
  });
  const updatesKey = useMemo(() => ["collab-updates", toolId], [toolId]);
  const updates = useQuery({
    queryKey: updatesKey,
    enabled: Boolean(tool?.connected),
    queryFn: () => api<CollabUpdate[]>(`/v1/me/collab/updates?tool=${encodeURIComponent(toolId ?? "")}`),
  });
  const live = useLiveUpdates((update) => {
    if (update.open && update.open.tool !== toolId) return;
    if (!update.open && update.provider !== tool?.provider) return;
    client.setQueryData<CollabUpdate[]>(updatesKey, (old) => (old?.some((u) => u.id === update.id) ? old : [update, ...(old ?? [])]));
    if (place.collection !== "updates") setFresh((n) => n + 1);
    if (update.open && update.open.kind === place.kind && update.open.id === place.id) {
      client.invalidateQueries({ queryKey: ["collab-item", toolId, place.kind, place.id] });
    }
  });
  if (tools.isLoading) return <div className="wrap"><Loading /></div>;
  if (tools.error) return <div className="wrap"><Problem error={tools.error} onRetry={() => tools.refetch()} /></div>;
  if (!tool || !tool.connected) {
    return (
      <div className="wrap">
        <PageHead title={tool?.name ?? toolId ?? ""} crumb={{ to: "/collab", label: t("collabTitle") }} />
        <p className="note">{tool?.configured ? t("collabNotConnected") : t("collabNotSetUp")}</p>
        {tool?.configured && (
          <button className="btn pri" onClick={() => connect.mutate()} disabled={connect.isPending}>
            {t("collabConnect")}
          </button>
        )}
        <Problem error={connect.error} />
      </div>
    );
  }
  const visible = tool.collections.filter((c) => !c.hidden);
  const collection = tool.collections.find((c) => c.id === place.collection);
  const showUpdates = place.collection === "updates" || !collection;
  const reading = Boolean(place.kind && place.id) || Boolean(place.action);
  const rail: { id: string; label: string; icon: IconName; badge?: number }[] = [
    ...visible.map((c) => ({ id: c.id, label: pick(lang, c.label), icon: COLLECTION_ICON[c.icon] ?? "list" })),
    ...(tool.live ? [{ id: "updates", label: t("collabUpdates"), icon: "pulse" as IconName, badge: fresh }] : []),
  ];
  const openUpdate = (u: CollabUpdate) => {
    if (!u.open) return;
    if (u.open.tool !== tool.id) navigate(`/collab/${u.open.tool}?k=${encodeURIComponent(u.open.kind)}&i=${encodeURIComponent(u.open.id)}`);
    else go({ kind: u.open.kind, id: u.open.id, action: null });
  };
  return (
    <div className={`cws layout-${tool.layout}${reading ? " reading" : ""}`}>
      <header className="cbar">
        <Link className="lk cup" to="/collab" aria-label={t("collabTitle")}>
          ‹
        </Link>
        <ToolMark tool={tool} big />
        <div className="grow">
          <h1>{tool.name}</h1>
          <small>
            {t("collabConnectedAs", { name: tool.account_name ?? "" })}
            {tool.live && (
              <span className={`clive ${live}`} role="status">
                {live === "live" ? t("collabLive") : live === "connecting" ? t("collabOffline") : ""}
              </span>
            )}
          </small>
        </div>
        <PersonalArea tool={tool} primary />
      </header>
      {tool.not_granted.length > 0 && (
        <div className="note">
          <span className="grow">{t("collabNotGranted")}</span>
          <button className="btn sm" disabled={connect.isPending} onClick={() => connect.mutate()}>
            {t("collabReconnect")}
          </button>
        </div>
      )}
      <div className="cpanes">
        <nav className="crail" aria-label={tool.name}>
          {rail.map((entry) => {
            const active = (entry.id === "updates" && showUpdates) || entry.id === place.collection || (collection?.hidden && entry.id === place.from);
            return (
              <button
                key={entry.id}
                className={active ? "on" : ""}
                aria-current={active || undefined}
                onClick={() => {
                  if (entry.id === "updates") setFresh(0);
                  go({ collection: entry.id, parent: null, parentName: null, q: "", kind: null, id: null, action: null });
                }}
              >
                <Icon name={entry.icon} />
                <span className="grow">{entry.label}</span>
                {entry.badge ? <span className="cnt">{entry.badge}</span> : null}
              </button>
            );
          })}
        </nav>
        {showUpdates ? (
          <Updates tool={tool} updates={updates.data ?? []} onOpen={openUpdate} />
        ) : (
          <ItemList tool={tool} collection={collection} place={place} go={go} />
        )}
        <Reader tool={tool} place={place} go={go} notice={notice} setNotice={setNotice} />
      </div>
    </div>
  );
}

/** Small helper for tests and other pages. */
export function collabPath(tool: string, item?: { kind: string; id: string }): string {
  return item ? `/collab/${tool}?k=${encodeURIComponent(item.kind)}&i=${encodeURIComponent(item.id)}` : `/collab/${tool}`;
}
