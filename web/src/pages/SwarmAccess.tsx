// Who reaches a swarm (`/v1/swarms/{id}/access`, app/api/routers/access.py):
// the caller's own level and why, and for the swarm's owners its
// visibility, the level everyone in the org gets, its owner team, its
// sponsor, the grants, and who actually reaches it.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { atLeast } from "../lib/access";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { useSession } from "../lib/session";
import type {
  AccessSource,
  Grant,
  OrgLevel,
  SwarmAccess,
  SwarmEffective,
  SwarmLevel,
  Team,
  Visibility,
} from "../lib/types";
import { ErrorNote, Loading } from "./common";
import { PersonField, usePeople } from "./people";
import type { People } from "./people";

export const LEVELS: SwarmLevel[] = ["view", "run", "edit", "own"];
export const VISIBILITIES: Visibility[] = ["private", "org", "restricted"];
const ORG_LEVELS: OrgLevel[] = ["view", "run", "edit", "by_role"];
const ROLE_KEY: Record<string, Key> = { admin: "roleAdmin", editor: "roleEditor", viewer: "roleViewer" };

export function LevelName({ level }: { level: SwarmLevel | null | undefined }) {
  const { t } = useI18n();
  return <>{level ? t(`lvl_${level}` as Key) : t("lvl_none")}</>;
}

export function orgLevelName(level: OrgLevel, t: (key: Key) => string): string {
  return level === "by_role" ? t("ol_by_role") : t(`lvl_${level}` as Key);
}

/** The org's teams, by id; none in a personal space. */
export function useTeams() {
  const session = useSession();
  const teams = useQuery({
    queryKey: ["teams"],
    queryFn: () => api<Team[]>("/v1/teams"),
    enabled: !session.isPersonal,
  });
  const list = teams.data ?? [];
  const byId = new Map(list.map((team) => [team.id, team]));
  return { list, name: (id: string | null | undefined) => (id ? byId.get(id)?.name ?? id : "") };
}

function SourceLine({ source, teamName }: { source: AccessSource; teamName: (id: string) => string }) {
  const { t, dateTime } = useI18n();
  const detail = source.detail as Record<string, string | null | undefined>;
  let extra = "";
  if (source.kind === "grant") {
    const type = detail.principal_type;
    extra =
      type === "team"
        ? `${t("principal_team")}: ${teamName(detail.principal_id ?? "")}`
        : type === "org"
          ? t("principal_org")
          : "";
    if (detail.expires_at) extra += `${extra ? " · " : ""}${t("expires")} ${dateTime(detail.expires_at)}`;
  } else if (source.kind === "owner_team" || source.kind === "maintainer") {
    extra = teamName(detail.team_id ?? "");
  } else if (source.kind === "org_default" && detail.org_level) {
    extra = orgLevelName(detail.org_level as OrgLevel, t);
  }
  return (
    <li>
      {t(`src_${source.kind}` as Key)}
      {extra && <> ({extra})</>}: <LevelName level={source.level} />
    </li>
  );
}

function Settings({ access, swarmId }: { access: SwarmAccess; swarmId: string }) {
  const { t } = useI18n();
  const client = useQueryClient();
  const teams = useTeams();
  const people = usePeople();
  const change = useMutation({
    mutationFn: (body: Record<string, unknown>) =>
      api<SwarmAccess>(`/v1/swarms/${swarmId}/access`, { method: "PATCH", body }),
    onSuccess: (next) => {
      client.setQueryData(["access", swarmId], next);
      client.invalidateQueries({ queryKey: ["swarm", swarmId] });
      client.invalidateQueries({ queryKey: ["swarms"] });
      client.invalidateQueries({ queryKey: ["effective", swarmId] });
    },
  });
  const [sponsor, setSponsor] = useState("");
  return (
    <div>
      <ErrorNote error={change.error} />
      <div className="f2">
        <div className="field">
          <label className="l" htmlFor="acc-vis">{t("visibility")}</label>
          <select
            id="acc-vis"
            className="in"
            value={access.visibility}
            disabled={change.isPending}
            onChange={(e) => change.mutate({ visibility: e.target.value })}
          >
            {VISIBILITIES.map((v) => (
              <option key={v} value={v}>{t(`vis_${v}` as Key)}</option>
            ))}
          </select>
          <small className="muted">{t(`visHint_${access.visibility}` as Key)}</small>
        </div>
        {access.visibility === "org" && (
          <div className="field">
            <label className="l" htmlFor="acc-orglevel">{t("orgLevel")}</label>
            <select
              id="acc-orglevel"
              className="in"
              value={access.org_level}
              disabled={change.isPending}
              onChange={(e) => change.mutate({ org_level: e.target.value })}
            >
              {ORG_LEVELS.map((l) => (
                <option key={l} value={l}>{orgLevelName(l, t)}</option>
              ))}
            </select>
          </div>
        )}
        <div className="field">
          <label className="l" htmlFor="acc-team">{t("ownerTeam")}</label>
          <select
            id="acc-team"
            className="in"
            value={access.owner_team_id ?? ""}
            disabled={change.isPending}
            onChange={(e) => change.mutate({ owner_team_id: e.target.value || null })}
          >
            <option value="">{t("noOwnerTeam")}</option>
            {teams.list.map((team) => (
              <option key={team.id} value={team.id}>{team.name}</option>
            ))}
            {access.owner_team_id && !teams.list.some((team) => team.id === access.owner_team_id) && (
              <option value={access.owner_team_id}>{access.owner_team_id}</option>
            )}
          </select>
        </div>
        <div className="field">
          <span className="l">{t("sponsor")}</span>
          <p>
            {access.sponsor_id ? people.name(access.sponsor_id) : t("noSponsor")}
          </p>
          <form
            className="row"
            onSubmit={(e) => {
              e.preventDefault();
              change.mutate({ sponsor_id: sponsor });
              setSponsor("");
            }}
          >
            <div className="grow">
              <PersonField
                id="acc-sponsor"
                value={sponsor}
                onChange={setSponsor}
                people={people}
                exclude={access.sponsor_id ? [access.sponsor_id] : []}
              />
            </div>
            <button className="btn sm" type="submit" disabled={!sponsor || change.isPending}>{t("save")}</button>
            {access.sponsor_id && (
              <button type="button" className="btn sm" disabled={change.isPending} onClick={() => change.mutate({ sponsor_id: null })}>
                {t("remove")}
              </button>
            )}
          </form>
        </div>
      </div>
    </div>
  );
}

function GrantRow({ grant, swarmId, people, teamName }: { grant: Grant; swarmId: string; people: People; teamName: (id: string) => string }) {
  const { t, dateTime } = useI18n();
  const client = useQueryClient();
  const revoke = useMutation({
    mutationFn: () => api<void>(`/v1/swarms/${swarmId}/access/grants/${grant.id}`, { method: "DELETE" }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ["access", swarmId] });
      client.invalidateQueries({ queryKey: ["effective", swarmId] });
    },
  });
  const who =
    grant.principal_type === "org"
      ? t("principal_org")
      : grant.principal_type === "team"
        ? `${t("principal_team")}: ${teamName(grant.principal_id)}`
        : people.name(grant.principal_id);
  return (
    <div className="item">
      <div className="t">
        <strong>{who}</strong> · <LevelName level={grant.level} />{" "}
        {!grant.active && <span className="badge need">{t("expired")}</span>}
        <small>
          {grant.expires_at ? `${t("expires")} ${dateTime(grant.expires_at)}` : t("noExpiry")}
          {grant.reason && <> · {grant.reason}</>}
          {grant.granted_by && <> · {t("grantedBy", { who: people.name(grant.granted_by) })}</>}
        </small>
        <ErrorNote error={revoke.error} />
      </div>
      <button className="btn sm danger" disabled={revoke.isPending} onClick={() => revoke.mutate()}>
        {t("revoke")}
      </button>
    </div>
  );
}

function AddGrant({ access, swarmId, people }: { access: SwarmAccess; swarmId: string; people: People }) {
  const { t } = useI18n();
  const client = useQueryClient();
  const teams = useTeams();
  const [type, setType] = useState<"user" | "team" | "org">("user");
  const [principal, setPrincipal] = useState("");
  const [level, setLevel] = useState<SwarmLevel>("view");
  const [expires, setExpires] = useState("");
  const [reason, setReason] = useState("");
  const add = useMutation({
    mutationFn: () =>
      api<Grant>(`/v1/swarms/${swarmId}/access/grants`, {
        body: {
          principal_type: type,
          ...(type === "org" ? {} : { principal_id: principal }),
          level,
          // The end of the chosen day, in the browser's time zone.
          ...(expires ? { expires_at: new Date(`${expires}T23:59:59`).toISOString() } : {}),
          ...(reason.trim() ? { reason: reason.trim() } : {}),
        },
      }),
    onSuccess: () => {
      setPrincipal("");
      setReason("");
      setExpires("");
      client.invalidateQueries({ queryKey: ["access", swarmId] });
      client.invalidateQueries({ queryKey: ["effective", swarmId] });
    },
  });
  const mine = access.my_access;
  return (
    <form
      className="agent"
      onSubmit={(e) => {
        e.preventDefault();
        add.mutate();
      }}
    >
      <strong>{t("addGrant")}</strong>
      <ErrorNote error={add.error} />
      <div className="f2">
        <div className="field">
          <label className="l" htmlFor="gr-type">{t("grantTo")}</label>
          <select
            id="gr-type"
            className="in"
            value={type}
            onChange={(e) => {
              setType(e.target.value as typeof type);
              setPrincipal("");
            }}
          >
            <option value="user">{t("principal_user")}</option>
            {teams.list.length > 0 && <option value="team">{t("principal_team")}</option>}
            <option value="org">{t("principal_org")}</option>
          </select>
        </div>
        {type === "user" && (
          <div className="field">
            <label className="l" htmlFor="gr-user">{t("principal_user")}</label>
            <PersonField id="gr-user" value={principal} onChange={setPrincipal} people={people} />
          </div>
        )}
        {type === "team" && (
          <div className="field">
            <label className="l" htmlFor="gr-team">{t("principal_team")}</label>
            <select id="gr-team" className="in" required value={principal} onChange={(e) => setPrincipal(e.target.value)}>
              <option value="">—</option>
              {teams.list.map((team) => (
                <option key={team.id} value={team.id}>{team.name}</option>
              ))}
            </select>
          </div>
        )}
        <div className="field">
          <label className="l" htmlFor="gr-level">{t("level")}</label>
          <select id="gr-level" className="in" value={level} onChange={(e) => setLevel(e.target.value as SwarmLevel)}>
            {LEVELS.filter((l) => atLeast(mine, l)).map((l) => (
              <option key={l} value={l}>{t(`lvl_${l}` as Key)}</option>
            ))}
          </select>
          <small className="muted">{t(`lvlHint_${level}` as Key)}</small>
        </div>
        <div className="field">
          <label className="l" htmlFor="gr-exp">{t("expires")}</label>
          <input id="gr-exp" className="in" type="date" value={expires} onChange={(e) => setExpires(e.target.value)} />
        </div>
        <div className="field">
          <label className="l" htmlFor="gr-reason">{t("reason")}</label>
          <input id="gr-reason" className="in" dir="auto" maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
        </div>
      </div>
      <button className="btn" type="submit" disabled={add.isPending || (type !== "org" && !principal)}>
        {t("addGrant")}
      </button>
    </form>
  );
}

function Effective({ swarmId, people, teamName }: { swarmId: string; people: People; teamName: (id: string) => string }) {
  const { t } = useI18n();
  const effective = useQuery({
    queryKey: ["effective", swarmId],
    queryFn: () => api<SwarmEffective>(`/v1/swarms/${swarmId}/access/effective`),
  });
  if (effective.isLoading) return <Loading />;
  if (!effective.data) return <ErrorNote error={effective.error} onRetry={() => effective.refetch()} />;
  return (
    <div>
      <h3>{t("whoReaches")}</h3>
      <div className="list">
        {effective.data.people.map((p) => (
          <div className="item" key={p.user_id}>
            <div className="t">
              <strong>{people.name(p.user_id)}</strong>
              {p.role && ROLE_KEY[p.role] && <> · {t(ROLE_KEY[p.role])}</>} · <LevelName level={p.level} />
              {!p.role && <small>{t("roleUnknown")}</small>}
              <ul className="muted why">
                {p.sources.map((s, i) => (
                  <SourceLine key={i} source={s} teamName={teamName} />
                ))}
              </ul>
            </div>
          </div>
        ))}
      </div>
      <p>
        <strong>{t("everyoneElse")}:</strong>{" "}
        {Object.entries(effective.data.everyone_else).map(([role, level], i) => (
          <span key={role}>
            {i > 0 && " · "}
            {ROLE_KEY[role] ? t(ROLE_KEY[role]) : role}: <LevelName level={level} />
          </span>
        ))}
      </p>
    </div>
  );
}

export function SwarmAccessPanel({ swarmId }: { swarmId: string }) {
  const { t } = useI18n();
  const session = useSession();
  const people = usePeople();
  const teams = useTeams();
  const [showEffective, setShowEffective] = useState(false);
  const access = useQuery({
    queryKey: ["access", swarmId],
    queryFn: () => api<SwarmAccess>(`/v1/swarms/${swarmId}/access`),
    retry: false,
  });
  // A server from before teams has no such endpoint: show nothing.
  if (access.isError || session.isPersonal) return null;
  if (!access.data) return null;
  const data = access.data;
  return (
    <section className="panel" aria-labelledby="access-title">
      <h2 id="access-title">{t("access")}</h2>
      <p className="muted">{t("accessSub")}</p>
      <p>
        <strong>{t("yourAccess", { level: data.my_access ? t(`lvl_${data.my_access}` as Key) : t("lvl_none") })}</strong>
        {data.my_access && <small className="muted"> · {t(`lvlHint_${data.my_access}` as Key)}</small>}
      </p>
      {data.my_uncapped && data.my_uncapped !== data.my_access && (
        <p className="muted">
          {t("cappedByRole", {
            level: data.my_access ? t(`lvl_${data.my_access}` as Key) : t("lvl_none"),
            uncapped: t(`lvl_${data.my_uncapped}` as Key),
          })}
        </p>
      )}
      {data.my_sources.length > 0 && (
        <details>
          <summary>{t("why")}</summary>
          <ul className="muted why">
            {data.my_sources.map((s, i) => (
              <SourceLine key={i} source={s} teamName={teams.name} />
            ))}
          </ul>
        </details>
      )}
      {!data.can_manage && (
        <p className="muted">
          {t("visibility")}: {t(`vis_${data.visibility}` as Key)}
          {data.owner_team_id && <> · {t("ownerTeam")}: {teams.name(data.owner_team_id)}</>}
          {data.sponsor_id && <> · {t("sponsor")}: {people.name(data.sponsor_id)}</>}
        </p>
      )}
      {data.can_manage && (
        <>
          <Settings access={data} swarmId={swarmId} />
          <h3>{t("grants")}</h3>
          {data.grants.length ? (
            <div className="list">
              {data.grants.map((g) => (
                <GrantRow key={g.id} grant={g} swarmId={swarmId} people={people} teamName={teams.name} />
              ))}
            </div>
          ) : (
            <p className="empty">{t("noGrants")}</p>
          )}
          <AddGrant access={data} swarmId={swarmId} people={people} />
          {showEffective ? (
            <Effective swarmId={swarmId} people={people} teamName={teams.name} />
          ) : (
            <button type="button" className="btn" onClick={() => setShowEffective(true)}>
              {t("showWhoReaches")}
            </button>
          )}
        </>
      )}
    </section>
  );
}

/** The access choices on a new swarm. */
export interface NewAccess {
  visibility: Visibility;
  org_level: OrgLevel;
  owner_team_id: string;
}

export function NewSwarmAccess({ value, onChange }: { value: NewAccess; onChange: (next: NewAccess) => void }) {
  const { t } = useI18n();
  const session = useSession();
  const teams = useTeams();
  if (session.isPersonal) return null;
  // An admin may pick any team; anyone else a team they're in.
  const choices = teams.list.filter((team) => session.isAdmin || team.my_membership);
  return (
    <section className="panel" aria-labelledby="new-access-title">
      <h2 id="new-access-title">{t("access")}</h2>
      <div className="f2">
        <div className="field">
          <label className="l" htmlFor="new-vis">{t("visibility")}</label>
          <select
            id="new-vis"
            className="in"
            value={value.visibility}
            onChange={(e) => onChange({ ...value, visibility: e.target.value as Visibility })}
          >
            {VISIBILITIES.map((v) => (
              <option key={v} value={v}>{t(`vis_${v}` as Key)}</option>
            ))}
          </select>
          <small className="muted">{t(`visHint_${value.visibility}` as Key)}</small>
        </div>
        {value.visibility === "org" && (
          <div className="field">
            <label className="l" htmlFor="new-orglevel">{t("orgLevel")}</label>
            <select
              id="new-orglevel"
              className="in"
              value={value.org_level}
              onChange={(e) => onChange({ ...value, org_level: e.target.value as OrgLevel })}
            >
              {ORG_LEVELS.map((l) => (
                <option key={l} value={l}>{orgLevelName(l, t)}</option>
              ))}
            </select>
          </div>
        )}
        {choices.length > 0 && (
          <div className="field">
            <label className="l" htmlFor="new-team">{t("ownerTeam")}</label>
            <select
              id="new-team"
              className="in"
              value={value.owner_team_id}
              onChange={(e) => onChange({ ...value, owner_team_id: e.target.value })}
            >
              <option value="">{t("noOwnerTeam")}</option>
              {choices.map((team) => (
                <option key={team.id} value={team.id}>{team.name}</option>
              ))}
            </select>
          </div>
        )}
      </div>
      {value.visibility === "private" && <p className="muted">{t("newSwarmPrivate")}</p>}
    </section>
  );
}
