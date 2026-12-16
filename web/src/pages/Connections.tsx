// Connections: the user's own accounts in other services (Slack,
// Confluence), connected through their sign-in (app/api/routers/
// integrations.py), the updates they bring, and the org's connections.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { IntegrationUpdate, OrgConnection, Provider, UserConnection } from "../lib/types";
import { ErrorNote, Loading, PageHead } from "./common";

function ReturnFromConnect() {
  const { t } = useI18n();
  const client = useQueryClient();
  const [params, setParams] = useSearchParams();
  const provider = params.get("integration");
  const status = params.get("status");
  const token = params.get("confirm_token");
  const done = () => setParams({}, { replace: true });
  const confirm = useMutation({
    mutationFn: () => api<UserConnection>("/v1/me/integrations/confirm", { body: { confirm_token: token } }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ["integrations"] });
      client.invalidateQueries({ queryKey: ["providers"] });
      done();
    },
  });
  if (!provider || !status) return null;
  if (status === "error") {
    return (
      <div className="note bad" role="alert">
        <span className="grow">{t("connectFailed", { provider, error: params.get("error") ?? "" })}</span>
        <button className="btn sm" onClick={done}>{t("close")}</button>
      </div>
    );
  }
  return (
    <div className="note" role="alert">
      <span className="grow">{t("confirmConnect", { provider, name: params.get("account_name") ?? "" })}</span>
      <ErrorNote error={confirm.error} />
      <button className="btn sm pri" disabled={confirm.isPending || !token} onClick={() => confirm.mutate()}>
        {t("connect")}
      </button>
      <button className="btn sm" onClick={done}>{t("cancel")}</button>
    </div>
  );
}

function Mine() {
  const { t, relative } = useI18n();
  const client = useQueryClient();
  const providers = useQuery({ queryKey: ["providers"], queryFn: () => api<Provider[]>("/v1/integrations/providers") });
  const mine = useQuery({ queryKey: ["integrations"], queryFn: () => api<UserConnection[]>("/v1/me/integrations") });
  const connect = useMutation({
    mutationFn: (provider: string) =>
      api<{ authorize_url: string }>(`/v1/me/integrations/${provider}/connect`, {
        body: { redirect_after: `${location.origin}${import.meta.env.BASE_URL}connections` },
      }),
    onSuccess: (started) => window.location.assign(started.authorize_url),
  });
  const refresh = () => {
    client.invalidateQueries({ queryKey: ["integrations"] });
    client.invalidateQueries({ queryKey: ["providers"] });
  };
  const disconnect = useMutation({
    mutationFn: (id: string) => api<void>(`/v1/me/integrations/${id}`, { method: "DELETE" }),
    onSuccess: refresh,
  });
  const sync = useMutation({
    mutationFn: (id: string) => api<{ new_updates: number }>(`/v1/me/integrations/${id}/sync`, { method: "POST" }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["updates"] }),
  });
  if (providers.isLoading || mine.isLoading) return <Loading />;
  return (
    <>
      <ErrorNote error={providers.error ?? mine.error ?? connect.error ?? disconnect.error ?? sync.error} />
      <div className="list">
        {(providers.data ?? []).map((p) => {
          const connection = mine.data?.find((c) => c.provider === p.name);
          return (
            <div className="item" key={p.name}>
              <div className="t">
                <strong>{p.display_name}</strong>
                <small>
                  {connection
                    ? `${t("connectedAs", { name: connection.account_name })}${
                        connection.last_synced_at ? ` · ${relative(connection.last_synced_at)}` : ""
                      }`
                    : p.configured
                      ? p.tools.join(", ")
                      : t("notConfigured")}
                </small>
                {sync.data && sync.variables === connection?.id && (
                  <small role="status">{t("synced", { n: sync.data.new_updates })}</small>
                )}
              </div>
              {connection ? (
                <div className="row">
                  {p.supports_sync && (
                    <button className="btn sm" disabled={sync.isPending} onClick={() => sync.mutate(connection.id)}>
                      {t("syncNow")}
                    </button>
                  )}
                  <button
                    className="btn sm danger"
                    disabled={disconnect.isPending}
                    onClick={() =>
                      window.confirm(t("confirmDelete", { name: `${p.display_name} (${connection.account_name})` })) &&
                      disconnect.mutate(connection.id)
                    }
                  >
                    {t("disconnect")}
                  </button>
                </div>
              ) : (
                <button className="btn sm pri" disabled={!p.configured || connect.isPending} onClick={() => connect.mutate(p.name)}>
                  {t("connect")}
                </button>
              )}
            </div>
          );
        })}
      </div>
    </>
  );
}

function Updates() {
  const { t, relative } = useI18n();
  const updates = useQuery({ queryKey: ["updates"], queryFn: () => api<IntegrationUpdate[]>("/v1/me/updates?limit=20") });
  if (updates.isLoading) return <Loading />;
  if (!updates.data?.length) return <p className="empty">{t("noUpdates")}</p>;
  return (
    <ul className="list">
      {updates.data.map((u) => (
        <li className="item" key={u.id}>
          <div className="t">
            {u.summary}
            <small>
              {u.provider} · {relative(u.occurred_at ?? u.received_at)}
            </small>
          </div>
        </li>
      ))}
    </ul>
  );
}

function OrgConnections() {
  const { t } = useI18n();
  const list = useQuery({ queryKey: ["org-connections"], queryFn: () => api<OrgConnection[]>("/v1/connections") });
  return (
    <section className="panel">
      <h2>{t("orgConnections")}</h2>
      <p className="muted">{t("orgConnectionsHint")}</p>
      <ErrorNote error={list.error} />
      {list.isLoading ? (
        <Loading />
      ) : list.data?.length ? (
        <ul className="list">
          {list.data.map((c) => (
            <li className="item" key={c.id}>
              <div className="t">
                <strong>{c.name}</strong>
                <small className="ltr">{c.kind}</small>
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <p className="empty">{t("noOrgConnections")}</p>
      )}
    </section>
  );
}

export function Connections() {
  const { t } = useI18n();
  const session = useSession();
  return (
    <div className="wrap">
      <PageHead title={t("connTitle")} sub={t("connSub")} />
      <ReturnFromConnect />
      <div className="cols">
        <section className="panel">
          <h2>{t("myConnections")}</h2>
          <Mine />
        </section>
        <section className="panel">
          <h2>{t("updates")}</h2>
          <Updates />
        </section>
      </div>
      {!session.isPersonal && <OrgConnections />}
    </div>
  );
}
