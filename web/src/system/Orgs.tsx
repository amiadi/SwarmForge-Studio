// /app/system/orgs: every organization of the installation, with its use
// in the last 30 days, so a system admin sees which are busy, idle or
// deactivated, and can open any of them in Zitadel.
import { useQuery } from "@tanstack/react-query";
import { Fragment, useMemo, useState } from "react";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { ErrorNote, Loading } from "../pages/common";
import { formatMoney, formatNumber } from "./Chart";
import { CopyButton, SysHead } from "./common";
import type { AdminOverview, SystemOrg, SystemOrgs } from "./types";

type Filter = "all" | "active" | "idle" | "inactive";

export function matchesOrg(org: SystemOrg, query: string, filter: Filter): boolean {
  const q = query.trim().toLowerCase();
  if (q && !`${org.name ?? ""} ${org.domain ?? ""} ${org.id}`.toLowerCase().includes(q)) return false;
  if (filter === "active") return org.runs_30d > 0;
  if (filter === "idle") return org.runs_30d === 0 && org.state !== "inactive";
  if (filter === "inactive") return org.state === "inactive";
  return true;
}

function StateBadge({ state }: { state: SystemOrg["state"] }) {
  const { t } = useI18n();
  const cls = state === "active" ? "ok" : state === "inactive" ? "part" : "mut";
  const known = ["active", "inactive", "removed", "unknown"].includes(state);
  return <span className={`badge ${cls}`}>{known ? t(`orgState_${state}` as Key) : state}</span>;
}

function OrgDetails({ org, zitadel }: { org: SystemOrg; zitadel: string | null }) {
  const { t, lang, dateTime } = useI18n();
  return (
    <div className="orgmore">
      <dl className="facts">
        <dt>{t("orgId")}</dt>
        <dd className="row">
          <span className="ltr">{org.id}</span>
          <CopyButton text={org.id} />
        </dd>
        {org.domain && (
          <>
            <dt>{t("orgDomain")}</dt>
            <dd className="ltr">{org.domain}</dd>
          </>
        )}
        <dt>{t("colCreated")}</dt>
        <dd>{org.created_at ? dateTime(org.created_at) : "–"}</dd>
        <dt>{t("stSwarms")}</dt>
        <dd className="num">{org.swarms}</dd>
        <dt>{t("stSchedules")}</dt>
        <dd className="num">{org.schedules_enabled}</dd>
        <dt>{t("stTokens")}</dt>
        <dd className="num">{formatNumber(org.tokens_30d, lang)}</dd>
        <dt>{t("stCost")}</dt>
        <dd className="num">{formatMoney(org.cost_30d, lang)}</dd>
      </dl>
      {zitadel && (
        <a
          className="btn sm"
          href={`${zitadel.replace(/\/$/, "")}/orgs`}
          target="_blank"
          rel="noreferrer"
        >
          {t("orgOpenInZitadel")} ↗
        </a>
      )}
    </div>
  );
}

export function SystemOrgsPage() {
  const { t, relative } = useI18n();
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [open, setOpen] = useState<string | null>(null);
  const orgs = useQuery({ queryKey: ["admin-orgs"], queryFn: () => api<SystemOrgs>("/v1/admin/orgs") });
  // The overview's console links, for "open in Zitadel" (already cached when
  // the admin came from the overview).
  const overview = useQuery({
    queryKey: ["admin-overview"],
    queryFn: () => api<AdminOverview>("/v1/admin/overview"),
    staleTime: 60_000,
  });
  const zitadel = overview.data?.consoles.zitadel ?? null;
  const shown = useMemo(
    () => (orgs.data?.organizations ?? []).filter((o) => matchesOrg(o, query, filter)),
    [orgs.data, query, filter],
  );
  const filters: [Filter, Key][] = [
    ["all", "orgsFilterAll"],
    ["active", "orgsFilterActive"],
    ["idle", "orgsFilterIdle"],
    ["inactive", "orgsFilterInactive"],
  ];
  return (
    <div className="wrap system">
      <SysHead icon="building" title={t("orgsTitle")} sub={t("orgsSub")} />
      <ErrorNote error={orgs.error} onRetry={() => orgs.refetch()} />
      {orgs.data && !orgs.data.names_available && (
        <div className="note" role="status">
          <span className="grow">{t("orgsNoNames", { why: orgs.data.note ?? "" })}</span>
        </div>
      )}
      <div className="row toolbar">
        <input
          className="in grow"
          type="search"
          dir="auto"
          value={query}
          placeholder={t("orgsSearch")}
          aria-label={t("orgsSearch")}
          onChange={(e) => setQuery(e.target.value)}
        />
        <div className="seg" role="group" aria-label={t("orgsTitle")}>
          {filters.map(([value, label]) => (
            <button key={value} aria-pressed={filter === value} onClick={() => setFilter(value)}>
              {t(label)}
            </button>
          ))}
        </div>
      </div>
      <section className="panel">
        {orgs.isLoading ? (
          <Loading />
        ) : shown.length === 0 ? (
          <p className="empty">{t("orgsNone")}</p>
        ) : (
          <div className="scroll">
            <table className="orgs">
              <thead>
                <tr>
                  <th>{t("colOrg")}</th>
                  <th>{t("colState")}</th>
                  <th>{t("colRuns30")}</th>
                  <th>{t("colFailed30")}</th>
                  <th>{t("stSwarms")}</th>
                  <th>{t("colLastRun")}</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((org) => (
                  <Fragment key={org.id}>
                    <tr className={open === org.id ? "open" : undefined}>
                      <td>
                        <button
                          className="linkish"
                          aria-expanded={open === org.id}
                          onClick={() => setOpen(open === org.id ? null : org.id)}
                        >
                          {org.name || <span className="ltr">{org.id}</span>}
                        </button>
                        {org.platform && <span className="badge mut">{t("orgPlatform")}</span>}
                        {org.domain && <small className="muted ltr">{org.domain}</small>}
                      </td>
                      <td>
                        <StateBadge state={org.state} />
                      </td>
                      <td className="num">{org.runs_30d}</td>
                      <td className="num">{org.failed_30d}</td>
                      <td className="num">{org.swarms}</td>
                      <td>{org.last_run_at ? relative(org.last_run_at) : t("never")}</td>
                    </tr>
                    {open === org.id && (
                      <tr className="more">
                        <td colSpan={6}>
                          <OrgDetails org={org} zitadel={zitadel} />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
