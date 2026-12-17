// Personal API keys (app/api/routers/api_keys.py): on the Account page a
// person makes, lists and revokes their own keys; on the Members page an
// org admin sees and can revoke every key in the org. The key itself is
// shown once, right after it's made.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { FormEvent } from "react";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { hasRole, useSession } from "../lib/session";
import type { ApiKey, ApiKeyCreated, MemberRole } from "../lib/types";
import { CopyButton } from "./CopyButton";
import { ErrorNote, Loading } from "./common";

const ROLES: MemberRole[] = ["viewer", "editor", "admin"];
const ROLE_KEY: Record<MemberRole, Key> = { admin: "roleAdmin", editor: "roleEditor", viewer: "roleViewer" };

/** The roles a key may have: at most the person's own role here (all of
 * them in their personal space). */
export function keyRoles(roles: string[], personal: boolean): MemberRole[] {
  return ROLES.filter((r) => personal || hasRole(roles, r));
}

function KeyRow({ item, showOwner, onRevoked }: { item: ApiKey; showOwner?: boolean; onRevoked: () => void }) {
  const { t, dateTime, relative } = useI18n();
  const revoke = useMutation({
    mutationFn: () => api<void>(`/v1/api-keys/${encodeURIComponent(item.id)}`, { method: "DELETE" }),
    onSuccess: onRevoked,
  });
  const state = item.revoked_at ? t("apiKeyRevoked") : item.active ? null : t("apiKeyExpired");
  return (
    <li className="item">
      <div className="t">
        <span>
          {item.name} <code dir="ltr">sfk_{item.prefix}_…</code>{" "}
          <span className="badge">{t(ROLE_KEY[item.role])}</span>
          {state && <span className="badge need"> {state}</span>}
        </span>
        <small>
          {[
            showOwner && t("apiKeyOwner", { user: item.user_id }),
            t("apiKeyExpires", { date: dateTime(item.expires_at) }),
            item.last_used_at ? t("apiKeyLastUsed", { when: relative(item.last_used_at) }) : t("apiKeyNeverUsed"),
          ]
            .filter(Boolean)
            .join(" · ")}
        </small>
        <ErrorNote error={revoke.error} />
      </div>
      {item.active && (
        <button
          className="btn sm danger"
          disabled={revoke.isPending}
          onClick={() => window.confirm(t("apiKeyConfirmRevoke", { name: item.name })) && revoke.mutate()}
        >
          {t("apiKeyRevoke")}
        </button>
      )}
    </li>
  );
}

function CreateForm({ roles }: { roles: MemberRole[] }) {
  const { t } = useI18n();
  const client = useQueryClient();
  const [name, setName] = useState("");
  const [role, setRole] = useState<MemberRole>("viewer");
  const [days, setDays] = useState(90);
  const create = useMutation({
    mutationFn: () =>
      api<ApiKeyCreated>("/v1/api-keys", { body: { name: name.trim(), role, expires_in_days: days } }),
    onSuccess: () => {
      setName("");
      client.invalidateQueries({ queryKey: ["api-keys"] });
    },
  });
  const created = create.data;
  if (created) {
    return (
      <div className="note" role="status">
        <div className="grow stack">
          <strong>{t("apiKeyShownOnce")}</strong>
          <code dir="ltr" className="ltr" data-testid="new-api-key">
            {created.key}
          </code>
        </div>
        <CopyButton text={created.key} />
        <button className="btn sm" onClick={() => create.reset()}>
          {t("apiKeyDone")}
        </button>
      </div>
    );
  }
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!name.trim()) return;
    create.mutate();
  };
  return (
    <form onSubmit={submit} className="stack">
      <h3>{t("apiKeyNew")}</h3>
      <label className="field">
        <span>{t("apiKeyName")}</span>
        <input className="in" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} required />
      </label>
      <label className="field">
        <span>{t("apiKeyRole")}</span>
        <select className="in" value={role} onChange={(e) => setRole(e.target.value as MemberRole)}>
          {roles.map((r) => (
            <option key={r} value={r}>
              {t(ROLE_KEY[r])}
            </option>
          ))}
        </select>
      </label>
      <label className="field">
        <span>{t("apiKeyDays")}</span>
        <input
          className="in"
          type="number"
          min={1}
          max={365}
          value={days}
          onChange={(e) => setDays(Number(e.target.value))}
          required
        />
      </label>
      <ErrorNote error={create.error} />
      <div className="row">
        <button className="btn pri" disabled={create.isPending || !name.trim() || roles.length === 0}>
          {t("apiKeyCreate")}
        </button>
      </div>
    </form>
  );
}

/** The Account page's section: the person's own keys in this space. */
export function ApiKeysSection() {
  const { t } = useI18n();
  const session = useSession();
  const client = useQueryClient();
  const keys = useQuery({ queryKey: ["api-keys", "mine"], queryFn: () => api<ApiKey[]>("/v1/api-keys") });
  const roles = keyRoles(session.me?.roles ?? [], session.isPersonal);
  return (
    <section className="panel">
      <h2>{t("apiKeys")}</h2>
      <p className="muted">{t("apiKeysHint")}</p>
      {keys.isLoading ? (
        <Loading />
      ) : (
        <>
          <ErrorNote error={keys.error} onRetry={() => keys.refetch()} />
          {keys.data?.length ? (
            <ul className="list">
              {keys.data.map((k) => (
                <KeyRow key={k.id} item={k} onRevoked={() => client.invalidateQueries({ queryKey: ["api-keys"] })} />
              ))}
            </ul>
          ) : (
            !keys.error && <p className="empty">{t("apiKeyNone")}</p>
          )}
        </>
      )}
      <CreateForm roles={roles} />
    </section>
  );
}

/** The Members page's section: every key in the org (admins only). */
export function OrgApiKeys() {
  const { t } = useI18n();
  const client = useQueryClient();
  const keys = useQuery({ queryKey: ["api-keys", "all"], queryFn: () => api<ApiKey[]>("/v1/api-keys?all=true") });
  return (
    <section className="panel">
      <h2>{t("apiKeysOrg")}</h2>
      <p className="muted">{t("apiKeysOrgHint")}</p>
      {keys.isLoading ? (
        <Loading />
      ) : (
        <>
          <ErrorNote error={keys.error} onRetry={() => keys.refetch()} />
          {keys.data?.length ? (
            <ul className="list">
              {keys.data.map((k) => (
                <KeyRow
                  key={k.id}
                  item={k}
                  showOwner
                  onRevoked={() => client.invalidateQueries({ queryKey: ["api-keys"] })}
                />
              ))}
            </ul>
          ) : (
            !keys.error && <p className="empty">{t("apiKeyNone")}</p>
          )}
        </>
      )}
    </section>
  );
}
