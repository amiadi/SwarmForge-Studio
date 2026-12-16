// The org's audit log (app/api/routers/security.py, app/api/audit.py):
// every change, newest first, with filters kept in the address so a
// view can be shared, paging by X-Total-Count, and a check of the hash
// chain whose fingerprint can be kept outside the system.
import { useInfiniteQuery, useMutation, useQuery } from "@tanstack/react-query";
import { Fragment, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api, apiFull } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import type { AuditChain, AuditEvent, Member } from "../lib/types";
import { ErrorNote, Loading, PageHead } from "./common";
import { memberName } from "./Members";

const PAGE = 50;
const OUTCOMES = ["success", "denied", "failure"] as const;
const OUTCOME_CLASS: Record<string, string> = { success: "ok", denied: "need", failure: "need" };

/** A date picked in the filter (local day) as the API's since/until. */
export function dayBound(day: string, end: boolean): string {
  const date = new Date(`${day}T00:00:00`);
  if (end) date.setDate(date.getDate() + 1);
  return date.toISOString();
}

function Outcome({ outcome }: { outcome: string }) {
  const { t } = useI18n();
  const known = (OUTCOMES as readonly string[]).includes(outcome);
  return (
    <span className={`badge ${OUTCOME_CLASS[outcome] ?? "mut"}`}>
      {known ? t(`out_${outcome}` as Key) : outcome}
    </span>
  );
}

function Chain() {
  const { t } = useI18n();
  const verify = useMutation({ mutationFn: () => api<AuditChain>("/v1/audit/verify") });
  const chain = verify.data;
  return (
    <section className="panel">
      <div className="row">
        <p className="muted grow">{t("chainHint")}</p>
        <button className="btn" disabled={verify.isPending} onClick={() => verify.mutate()}>
          {t("checkChain")}
        </button>
      </div>
      <ErrorNote error={verify.error} />
      {chain && (
        <div className={`note ${chain.ok ? "good" : "bad"}`} role="status">
          <span className="grow">
            {chain.ok
              ? t("chainOk", { n: chain.events_checked, seq: chain.head_seq ?? 0 })
              : t("chainBad", { seq: chain.first_invalid_seq ?? "?", reason: chain.reason ?? "" })}
            {chain.ok && chain.head_hash && <code className="ltr secret">{chain.head_hash}</code>}
          </span>
        </div>
      )}
    </section>
  );
}

export function Audit() {
  const { t, relative, dateTime } = useI18n();
  const [params, setParams] = useSearchParams();
  const action = params.get("action") ?? "";
  const outcome = params.get("outcome") ?? "";
  const since = params.get("since") ?? "";
  const until = params.get("until") ?? "";
  const [actionText, setActionText] = useState(action);
  useEffect(() => setActionText(action), [action]);
  const [open, setOpen] = useState<string | null>(null);

  const set = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
  };

  // Names for the people in the log; the log itself keeps ids.
  const members = useQuery({ queryKey: ["members"], queryFn: () => api<Member[]>("/v1/members"), retry: false });
  const names = new Map((members.data ?? []).map((m) => [m.user_id, memberName(m)]));
  const who = (e: AuditEvent) =>
    e.actor_type === "user" && e.actor_id ? (names.get(e.actor_id) ?? e.actor_id) : e.actor_id ?? t("system");

  const events = useInfiniteQuery({
    queryKey: ["audit", { action, outcome, since, until }],
    initialPageParam: 0,
    queryFn: async ({ pageParam }) => {
      const query = new URLSearchParams({ limit: String(PAGE), offset: String(pageParam) });
      if (action) query.set("action", action);
      if (outcome) query.set("outcome", outcome);
      if (since) query.set("since", dayBound(since, false));
      if (until) query.set("until", dayBound(until, true));
      const { data, headers } = await apiFull<AuditEvent[]>(`/v1/audit/events?${query}`);
      return { events: data, total: Number(headers.get("X-Total-Count") ?? data.length), offset: pageParam };
    },
    getNextPageParam: (last) =>
      last.offset + last.events.length < last.total ? last.offset + last.events.length : undefined,
  });
  const all = events.data?.pages.flatMap((p) => p.events) ?? [];
  const total = events.data?.pages[0]?.total ?? 0;

  return (
    <div className="wrap">
      <PageHead title={t("auditTitle")} sub={t("auditSub")} />
      <div className="panel">
        <form
          className="row"
          role="search"
          onSubmit={(e) => {
            e.preventDefault();
            set("action", actionText.trim());
          }}
        >
          <input
            className="in grow ltr"
            dir="ltr"
            type="search"
            placeholder={t("actionFilter")}
            aria-label={t("action")}
            value={actionText}
            onChange={(e) => setActionText(e.target.value)}
          />
          <select className="in" aria-label={t("outcome")} value={outcome} onChange={(e) => set("outcome", e.target.value)}>
            <option value="">{t("outcome")}: {t("all")}</option>
            {OUTCOMES.map((o) => (
              <option key={o} value={o}>
                {t(`out_${o}` as Key)}
              </option>
            ))}
          </select>
          <label className="chip">
            {t("from")}
            <input className="in" type="date" value={since} onChange={(e) => set("since", e.target.value)} />
          </label>
          <label className="chip">
            {t("to")}
            <input className="in" type="date" value={until} onChange={(e) => set("until", e.target.value)} />
          </label>
        </form>
      </div>
      <div className="panel">
        <ErrorNote error={events.error} onRetry={() => events.refetch()} />
        {events.isLoading ? (
          <Loading />
        ) : all.length ? (
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>{t("when")}</th>
                  <th>{t("who")}</th>
                  <th>{t("action")}</th>
                  <th>{t("outcome")}</th>
                  <th className="hide-s">{t("target")}</th>
                </tr>
              </thead>
              <tbody>
                {all.map((e) => (
                  <Fragment key={e.id}>
                    <tr className={open === e.id ? "open" : undefined}>
                      <td title={dateTime(e.created_at)}>
                        <button
                          className="lk"
                          aria-expanded={open === e.id}
                          onClick={() => setOpen(open === e.id ? null : e.id)}
                        >
                          {relative(e.created_at)}
                        </button>
                      </td>
                      <td>{who(e)}</td>
                      <td>
                        <span className="ltr">{e.action}</span>
                      </td>
                      <td>
                        <Outcome outcome={e.outcome} />
                      </td>
                      <td className="hide-s">
                        {e.resource_type && (
                          <span className="ltr">
                            {e.resource_type}
                            {e.resource_id ? ` ${e.resource_id}` : ""}
                          </span>
                        )}
                      </td>
                    </tr>
                    {open === e.id && (
                      <tr className="open">
                        <td colSpan={5}>
                          <small>
                            #{e.seq} · {dateTime(e.created_at)}
                            {e.ip_address && (
                              <>
                                {" · "}
                                {t("address")}: <span className="ltr">{e.ip_address}</span>
                              </>
                            )}
                            {e.user_agent && (
                              <>
                                {" · "}
                                {t("browser")}: <span className="ltr">{e.user_agent}</span>
                              </>
                            )}
                          </small>
                          {Object.keys(e.details).length > 0 && <pre className="out">{JSON.stringify(e.details, null, 2)}</pre>}
                          <small>
                            {t("fingerprint")}: <span className="ltr">{e.hash}</span>
                          </small>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="empty">{t("noAudit")}</p>
        )}
        {all.length > 0 && (
          <div className="row">
            <span className="muted grow">{t("shownOf", { shown: all.length, total })}</span>
            {events.hasNextPage && (
              <button className="btn" disabled={events.isFetchingNextPage} onClick={() => events.fetchNextPage()}>
                {t("loadMore")}
              </button>
            )}
          </div>
        )}
      </div>
      <Chain />
    </div>
  );
}
