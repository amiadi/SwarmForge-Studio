// /app/system/admins: who runs the whole installation. Give the role by
// email (platform org users only), take it back (never your own), and
// line up Grafana and Temporal access when a role was changed in Zitadel.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import { ErrorNote, Loading } from "../pages/common";
import { SysHead } from "./common";

interface SystemAdmin {
  user_id: string;
  email: string | null;
  display_name: string | null;
  username: string | null;
  state: string;
  tools_access: boolean;
}

export function SystemAdmins() {
  const { t } = useI18n();
  const session = useSession();
  const client = useQueryClient();
  const [email, setEmail] = useState("");
  const admins = useQuery({ queryKey: ["admin-admins"], queryFn: () => api<SystemAdmin[]>("/v1/admin/system-admins") });
  const refresh = () => client.invalidateQueries({ queryKey: ["admin-admins"] });
  const grant = useMutation({
    mutationFn: () => api<{ user_id: string; changed: boolean }>("/v1/admin/system-admins", { body: { email: email.trim() } }),
    onSuccess: () => {
      setEmail("");
      void refresh();
    },
  });
  const revoke = useMutation({
    mutationFn: (id: string) => api(`/v1/admin/system-admins/${encodeURIComponent(id)}`, { method: "DELETE" }),
    onSuccess: refresh,
  });
  const sync = useMutation({
    mutationFn: () => api<{ added: string[]; removed: string[] }>("/v1/admin/system-admins/sync", { method: "POST" }),
    onSuccess: refresh,
  });
  const me = session.me?.user_id;
  const name = (a: SystemAdmin) => a.display_name || a.email || a.username || a.user_id;
  return (
    <div className="wrap system">
      <SysHead icon="shield" title={t("saTitle")} sub={t("saSub")} />
      <ErrorNote error={admins.error} onRetry={() => admins.refetch()} />
      <section className="panel">
        {admins.isLoading ? (
          <Loading />
        ) : (
          <ul className="list">
            {(admins.data ?? []).map((a) => (
              <li key={a.user_id} className="item">
                <span className="av" aria-hidden="true">
                  {name(a).slice(0, 1).toUpperCase()}
                </span>
                <span className="t">
                  {name(a)} {a.user_id === me && <span className="badge mut">{t("saYou")}</span>}
                  {a.email && a.display_name && <small className="ltr">{a.email}</small>}
                </span>
                {a.tools_access ? (
                  <span className="badge ok">{t("saTools")}</span>
                ) : (
                  <span className="badge part">{t("saToolsMissing")}</span>
                )}
                {a.user_id === me ? (
                  <small className="muted">{t("saRevokeSelf")}</small>
                ) : (
                  <button
                    className="btn sm danger"
                    disabled={revoke.isPending}
                    onClick={() => window.confirm(t("saRevokeConfirm", { name: name(a) })) && revoke.mutate(a.user_id)}
                  >
                    {t("saRevoke")}
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
        <ErrorNote error={revoke.error} />
      </section>
      <section className="panel">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (email.trim()) grant.mutate();
          }}
        >
          <h2>
            <label htmlFor="sa-email">{t("saGrant")}</label>
          </h2>
          <p className="hint">{t("saGrantHint")}</p>
          <div className="row">
            <input id="sa-email" className="in ltr grow" dir="ltr" type="email" value={email} placeholder="name@example.com" onChange={(e) => setEmail(e.target.value)} />
            <button className="btn pri" disabled={!email.trim() || grant.isPending}>
              {t("saGrantButton")}
            </button>
          </div>
          <ErrorNote error={grant.error} />
          {grant.data && (
            <div className="note good" role="status">
              <span className="grow">{grant.data.changed ? t("saGranted") : t("saAlready")}</span>
            </div>
          )}
        </form>
      </section>
      <section className="panel">
        <div className="row">
          <div className="grow">
            <h2>{t("saSync")}</h2>
            <p className="hint">{t("saSyncHint")}</p>
          </div>
          <button className="btn" disabled={sync.isPending} onClick={() => sync.mutate()}>
            {t("saSync")}
          </button>
        </div>
        <ErrorNote error={sync.error} />
        {sync.data && <p className="muted">{t("saSynced", { added: sync.data.added.length, removed: sync.data.removed.length })}</p>}
      </section>
    </div>
  );
}
