// Teams (`/v1/teams`, app/api/routers/teams.py): groups of people in an
// organization. Anyone in the org sees them; an org admin makes and
// deletes them; a team's maintainers rename it and manage its members;
// anyone may leave a team.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { Team, TeamMember } from "../lib/types";
import { ErrorNote, Loading, PageHead } from "./common";
import { PersonField, usePeople } from "./people";
import type { People } from "./people";

function NewTeamForm({ onDone }: { onDone: () => void }) {
  const { t } = useI18n();
  const client = useQueryClient();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const create = useMutation({
    mutationFn: () =>
      api<Team>("/v1/teams", { body: { name: name.trim(), description: description.trim() || null } }),
    onSuccess: (team) => {
      client.invalidateQueries({ queryKey: ["teams"] });
      navigate(`/teams/${team.id}`);
    },
  });
  return (
    <form
      className="panel"
      onSubmit={(e) => {
        e.preventDefault();
        create.mutate();
      }}
    >
      <h2>{t("newTeam")}</h2>
      <ErrorNote error={create.error} />
      <div className="f2">
        <div className="field">
          <label className="l" htmlFor="team-name">{t("teamName")}</label>
          <input id="team-name" className="in" dir="auto" required maxLength={100} value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="field">
          <label className="l" htmlFor="team-desc">{t("description")}</label>
          <input id="team-desc" className="in" dir="auto" maxLength={2000} value={description} onChange={(e) => setDescription(e.target.value)} />
        </div>
      </div>
      <div className="row">
        <button className="btn pri" type="submit" disabled={create.isPending || !name.trim()}>{t("save")}</button>
        <button type="button" className="btn" onClick={onDone}>{t("cancel")}</button>
      </div>
    </form>
  );
}

function Membership({ team }: { team: Team }) {
  const { t } = useI18n();
  if (team.my_membership === "maintainer") return <span className="badge ok">{t("youMaintain")}</span>;
  if (team.my_membership === "member") return <span className="badge mut">{t("youMember")}</span>;
  return null;
}

export function Teams() {
  const { t } = useI18n();
  const session = useSession();
  const teams = useQuery({ queryKey: ["teams"], queryFn: () => api<Team[]>("/v1/teams") });
  const [adding, setAdding] = useState(false);
  const canCreate = session.isAdmin && !session.isPersonal;
  return (
    <div className="wrap">
      <PageHead title={t("teamsTitle")} sub={t("teamsSub")}>
        {canCreate && !adding && (
          <button className="btn pri" onClick={() => setAdding(true)}>{t("newTeam")}</button>
        )}
      </PageHead>
      {adding && <NewTeamForm onDone={() => setAdding(false)} />}
      <ErrorNote error={teams.error} onRetry={() => teams.refetch()} />
      <section className="panel">
        {teams.isLoading ? (
          <Loading />
        ) : teams.data?.length ? (
          <div className="list">
            {teams.data.map((team) => (
              <div className="item" key={team.id}>
                <div className="t">
                  <Link className="lk" to={`/teams/${team.id}`}>
                    <strong>{team.name}</strong>
                  </Link>{" "}
                  <Membership team={team} />
                  {team.description && <small>{team.description}</small>}
                </div>
                <span className="muted">
                  {t("membersCount", { n: team.member_count })} · {t("swarmsOwned", { n: team.swarm_count })}
                </span>
              </div>
            ))}
          </div>
        ) : (
          <p className="empty">{t("noTeams")}</p>
        )}
      </section>
    </div>
  );
}

function MemberRow({
  team,
  member,
  people,
  canManage,
}: {
  team: Team;
  member: TeamMember;
  people: People;
  canManage: boolean;
}) {
  const { t } = useI18n();
  const session = useSession();
  const client = useQueryClient();
  const navigate = useNavigate();
  const url = `/v1/teams/${team.id}/members/${encodeURIComponent(member.user_id)}`;
  const isMe = member.user_id === session.me?.user_id;
  const refresh = () => {
    client.invalidateQueries({ queryKey: ["team", team.id] });
    client.invalidateQueries({ queryKey: ["teams"] });
  };
  const toggle = useMutation({
    mutationFn: () => api<TeamMember>(url, { method: "PATCH", body: { maintainer: !member.maintainer } }),
    onSuccess: refresh,
  });
  const remove = useMutation({
    mutationFn: () => api<void>(url, { method: "DELETE" }),
    onSuccess: () => {
      refresh();
      if (isMe && !session.isAdmin) navigate("/teams");
    },
  });
  const name = people.name(member.user_id);
  return (
    <div className="item">
      <div className="t">
        <strong>{name}</strong>{" "}
        {member.maintainer && <span className="badge part">{t("maintainer")}</span>}
        <ErrorNote error={toggle.error ?? remove.error} />
      </div>
      {canManage && (
        <button className="btn sm" disabled={toggle.isPending} onClick={() => toggle.mutate()}>
          {member.maintainer ? t("makeMember") : t("makeMaintainer")}
        </button>
      )}
      {(canManage || isMe) && (
        <button
          className="btn sm danger"
          disabled={remove.isPending}
          onClick={() =>
            window.confirm(isMe ? `${t("leaveTeam")}?` : t("confirmDelete", { name })) && remove.mutate()
          }
        >
          {isMe ? t("leaveTeam") : t("remove")}
        </button>
      )}
    </div>
  );
}

function AddMember({ team, people }: { team: Team; people: People }) {
  const { t } = useI18n();
  const client = useQueryClient();
  const [userId, setUserId] = useState("");
  const [maintainer, setMaintainer] = useState(false);
  const add = useMutation({
    mutationFn: () => api<TeamMember>(`/v1/teams/${team.id}/members`, { body: { user_id: userId, maintainer } }),
    onSuccess: () => {
      setUserId("");
      setMaintainer(false);
      client.invalidateQueries({ queryKey: ["team", team.id] });
      client.invalidateQueries({ queryKey: ["teams"] });
    },
  });
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        add.mutate();
      }}
    >
      <ErrorNote error={add.error} />
      <div className="row">
        <div className="field grow">
          <label className="l" htmlFor="tm-user">{t("addMember")}</label>
          <PersonField
            id="tm-user"
            value={userId}
            onChange={setUserId}
            people={people}
            exclude={(team.members ?? []).map((m) => m.user_id)}
          />
        </div>
        <label className="chip">
          <input type="checkbox" checked={maintainer} onChange={(e) => setMaintainer(e.target.checked)} />
          {t("maintainer")}
        </label>
        <button className="btn" type="submit" disabled={add.isPending || !userId}>{t("add")}</button>
      </div>
    </form>
  );
}

export function TeamView() {
  const { id = "" } = useParams();
  const { t } = useI18n();
  const session = useSession();
  const client = useQueryClient();
  const navigate = useNavigate();
  const people = usePeople();
  const team = useQuery({ queryKey: ["team", id], queryFn: () => api<Team>(`/v1/teams/${id}`) });
  const [draft, setDraft] = useState<{ name: string; description: string } | null>(null);
  const save = useMutation({
    mutationFn: (body: { name: string; description: string | null }) =>
      api<Team>(`/v1/teams/${id}`, { method: "PATCH", body }),
    onSuccess: () => {
      setDraft(null);
      client.invalidateQueries({ queryKey: ["team", id] });
      client.invalidateQueries({ queryKey: ["teams"] });
    },
  });
  const remove = useMutation({
    mutationFn: () => api<void>(`/v1/teams/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ["teams"] });
      navigate("/teams");
    },
  });

  if (team.isLoading) return <div className="wrap"><Loading /></div>;
  if (!team.data) return <div className="wrap"><ErrorNote error={team.error} /></div>;
  const data = team.data;
  const canManage = (session.isAdmin && !session.isPersonal) || data.my_membership === "maintainer";
  const members = data.members ?? [];
  return (
    <div className="wrap">
      <PageHead
        title={data.name}
        crumb={{ to: "/teams", label: t("teamsTitle") }}
        sub={data.description ?? undefined}
      >
        {canManage && !draft && (
          <button className="btn" onClick={() => setDraft({ name: data.name, description: data.description ?? "" })}>
            {t("edit")}
          </button>
        )}
        {session.isAdmin && !session.isPersonal && (
          <button
            className="btn danger"
            disabled={remove.isPending}
            onClick={() =>
              window.confirm(`${t("confirmDelete", { name: data.name })}\n${t("deleteTeamWarn")}`) && remove.mutate()
            }
          >
            {t("delete")}
          </button>
        )}
      </PageHead>
      <ErrorNote error={remove.error} />
      {draft && (
        <form
          className="panel"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate({ name: draft.name.trim(), description: draft.description.trim() || null });
          }}
        >
          <ErrorNote error={save.error} />
          <div className="f2">
            <div className="field">
              <label className="l" htmlFor="team-name">{t("teamName")}</label>
              <input id="team-name" className="in" dir="auto" required maxLength={100} value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
            </div>
            <div className="field">
              <label className="l" htmlFor="team-desc">{t("description")}</label>
              <input id="team-desc" className="in" dir="auto" maxLength={2000} value={draft.description} onChange={(e) => setDraft({ ...draft, description: e.target.value })} />
            </div>
          </div>
          <div className="row">
            <button className="btn pri" type="submit" disabled={save.isPending}>{t("save")}</button>
            <button type="button" className="btn" onClick={() => setDraft(null)}>{t("cancel")}</button>
          </div>
        </form>
      )}
      <section className="panel" aria-labelledby="team-members">
        <h2 id="team-members">{t("teamMembers")}</h2>
        <p className="muted">
          {t("teamMaintainerHint")} {t("swarmsOwned", { n: data.swarm_count })}
        </p>
        {members.length ? (
          <div className="list">
            {members.map((m) => (
              <MemberRow key={m.user_id} team={data} member={m} people={people} canManage={canManage} />
            ))}
          </div>
        ) : (
          <p className="empty">{t("noTeamMembers")}</p>
        )}
        {canManage && <AddMember team={data} people={people} />}
      </section>
    </div>
  );
}
