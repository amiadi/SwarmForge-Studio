// The "needs you" list at the top of the home page (GET /v1/attention,
// app/api/attention.py): the few things to act on in this space, most
// pressing first, each with where to go and a Clear button. Instead of
// counters that say how many, it says what and where.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import type { AttentionItem, AttentionList } from "../lib/types";
import { ErrorNote, Loading } from "./common";

export const ATTENTION_KEY = ["attention"];
// How many show before "Show all".
const SHOWN = 6;

export function itemLink(item: AttentionItem): string {
  switch (item.kind) {
    case "run_failed":
      return `/runs/${item.target_id}`;
    case "api_key_expiring":
      return "/account";
    default:
      return `/swarms/${item.swarm_id ?? item.target_id}`;
  }
}

function titleKey(item: AttentionItem): Key {
  switch (item.kind) {
    case "run_failed":
      return "nyRunFailed";
    case "schedule_paused":
      return "nySchedulePaused";
    case "schedule_failing":
      return "nyScheduleFailing";
    case "api_key_expiring":
      return item.extra.expired === "true" ? "nyKeyExpired" : "nyKeyExpiring";
    case "swarm_no_sponsor":
      return "nyNoSponsor";
  }
}

export function NeedsYou() {
  const { t, relative, dateTime } = useI18n();
  const client = useQueryClient();
  const [all, setAll] = useState(false);
  const list = useQuery({
    queryKey: ATTENTION_KEY,
    queryFn: () => api<AttentionList>("/v1/attention"),
    refetchInterval: 30_000,
  });
  const done = () => client.invalidateQueries({ queryKey: ATTENTION_KEY });
  const clear = useMutation({
    mutationFn: (key: string) =>
      api<void>("/v1/attention/dismissals", { method: "POST", body: { key } }),
    onSuccess: done,
  });
  const restore = useMutation({
    mutationFn: () => api<void>("/v1/attention/dismissals", { method: "DELETE" }),
    onSuccess: done,
  });

  const title = (item: AttentionItem) =>
    t(titleKey(item), {
      swarm: item.swarm_name ?? "",
      name: item.name ?? "",
      when: dateTime(item.at),
    });

  if (list.isLoading) return <section className="panel needs"><Loading /></section>;
  const items = list.data?.items ?? [];
  const cleared = list.data?.dismissed ?? 0;
  return (
    <section className="panel needs" aria-labelledby="needs-title">
      <div className="row">
        <h2 id="needs-title" className="grow">
          {t("nyTitle")}
          {items.length > 0 && <span className="badge need">{items.length}</span>}
        </h2>
        {cleared > 0 && (
          <button className="btn sm" disabled={restore.isPending} onClick={() => restore.mutate()}>
            {t("nyShowCleared", { n: cleared })}
          </button>
        )}
      </div>
      <ErrorNote error={list.error ?? clear.error ?? restore.error} onRetry={() => list.refetch()} />
      {items.length === 0 ? (
        <p className="empty">{t("nyNothing")}</p>
      ) : (
        <ul className="list needs-list">
          {(all ? items : items.slice(0, SHOWN)).map((item) => (
            <li key={item.key} className={`item sev-${item.severity}`}>
              <span className={`dot ${item.severity}`} aria-hidden="true" />
              <div className="grow">
                <Link className="lk t" to={itemLink(item)}>
                  {title(item)}
                </Link>
                {item.detail && (
                  <small className="muted detail" dir="auto">
                    {item.detail}
                  </small>
                )}
              </div>
              <time className="muted" dateTime={item.at} title={dateTime(item.at)}>
                {relative(item.at)}
              </time>
              <button
                className="btn sm"
                aria-label={t("nyClearLabel", { what: title(item) })}
                disabled={clear.isPending}
                onClick={() => clear.mutate(item.key)}
              >
                {t("nyClear")}
              </button>
            </li>
          ))}
        </ul>
      )}
      {items.length > SHOWN && !all && (
        <button className="btn sm" onClick={() => setAll(true)}>
          {t("nyMore", { n: items.length - SHOWN })}
        </button>
      )}
    </section>
  );
}
