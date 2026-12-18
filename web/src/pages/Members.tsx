// Members and invitations (app/api/routers/members.py, which works
// through Zitadel): invite by email, change a member's role, send an
// invitation again, remove, and hand the admin role over to someone
// else. An admin's own role changes only by handing over, so an org
// never ends up without one.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, api } from "../lib/api";
import { loadConfig, signOut } from "../lib/auth";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { Member, MemberHandedOver, MemberInvited, MemberRole } from "../lib/types";
import { OrgApiKeys } from "./ApiKeys";
import { CopyButton } from "./CopyButton";
import { ErrorNote, Loading, PageHead } from "./common";

const ROLES: MemberRole[] = ["viewer", "editor", "admin"];
const ROLE_KEY: Record<MemberRole, Key> = { admin: "roleAdmin", editor: "roleEditor", viewer: "roleViewer" };

export function memberName(m: Pick<Member, "display_name" | "email" | "username" | "user_id">): string {
  return m.display_name || m.email || m.username || m.user_id;
}

function InviteForm({ onDone }: { onDone: () => void }) {
  const { t } = useI18n();
  const client = useQueryClient();
  const [email, setEmail] = useState("");
  const [givenName, setGivenName] = useState("");
  const [familyName, setFamilyName] = useState("");
  const [role, setRole] = useState<MemberRole>("editor");
  const invite = useMutation({
    mutationFn: () =>
      api<MemberInvited>("/v1/members/invitations", {
        body: {
          email: email.trim(),
          role,
          ...(givenName.trim() ? { given_name: givenName.trim() } : {}),
          ...(familyName.trim() ? { family_name: familyName.trim() } : {}),
        },
      }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["members"] }),
  });
  const done = invite.data;
  return (
    <form
      className="panel"
      onSubmit={(e) => {
        e.preventDefault();
        invite.mutate();
      }}
    >
      <h2>{t("inviteTitle")}</h2>
      <ErrorNote error={invite.error} />
      {done ? (
        <>
          <div className="note" role="status">
            <span className="grow">
              {done.invite_link
                ? t("inviteLink", { email: done.email ?? "" })
                : done.created
                  ? t("inviteSent", { email: done.email ?? "" })
                  : t("inviteGranted", { email: done.email ?? "" })}
            </span>
          </div>
          {done.invite_link && (
            <div className="row">
              <code className="ltr grow secret">{done.invite_link}</code>
              <CopyButton text={done.invite_link} />
            </div>
          )}
          <div className="row">
            <span className="grow" />
            <button
              type="button"
              className="btn"
              onClick={() => {
                invite.reset();
                setEmail("");
                setGivenName("");
                setFamilyName("");
              }}
            >
              {t("invite")}
            </button>
            <button type="button" className="btn pri" onClick={onDone}>
              {t("close")}
            </button>
          </div>
        </>
      ) : (
        <>
          <div className="f2">
            <div className="field">
              <label className="l" htmlFor="m-email">{t("email")}</label>
              <input id="m-email" className="in ltr" dir="ltr" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
            </div>
            <div className="field">
              <label className="l" htmlFor="m-role">{t("role")}</label>
              <select id="m-role" className="in" value={role} onChange={(e) => setRole(e.target.value as MemberRole)}>
                {ROLES.map((r) => (
                  <option key={r} value={r}>{t(ROLE_KEY[r])}</option>
                ))}
              </select>
            </div>
            <div className="field">
              <label className="l" htmlFor="m-given">{t("givenName")}</label>
              <input id="m-given" className="in" dir="auto" maxLength={200} value={givenName} onChange={(e) => setGivenName(e.target.value)} />
            </div>
            <div className="field">
              <label className="l" htmlFor="m-family">{t("familyName")}</label>
              <input id="m-family" className="in" dir="auto" maxLength={200} value={familyName} onChange={(e) => setFamilyName(e.target.value)} />
            </div>
          </div>
          <p className="muted">{t("roleHint")}</p>
          <div className="row">
            <span className="grow" />
            <button type="button" className="btn" onClick={onDone}>{t("cancel")}</button>
            <button type="submit" className="btn pri" disabled={invite.isPending}>{t("sendInvite")}</button>
          </div>
        </>
      )}
    </form>
  );
}

function RemovePanel({ member, onDone }: { member: Member; onDone: () => void }) {
  const { t } = useI18n();
  const client = useQueryClient();
  const [deleteUser, setDeleteUser] = useState(false);
  const remove = useMutation({
    mutationFn: () =>
      api<void>(`/v1/members/${encodeURIComponent(member.user_id)}${deleteUser ? "?delete_user=true" : ""}`, {
        method: "DELETE",
      }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ["members"] });
      onDone();
    },
  });
  return (
    <div className="note bad" role="alertdialog" aria-label={t("removeMember")}>
      <div className="grow">
        <p>{t("removeWarn", { name: memberName(member) })}</p>
        <label className="chip">
          <input type="checkbox" checked={deleteUser} onChange={(e) => setDeleteUser(e.target.checked)} />
          {t("alsoDeleteUser")}
        </label>
        <ErrorNote error={remove.error} />
      </div>
      <button className="btn sm" onClick={onDone}>{t("cancel")}</button>
      <button className="btn sm danger" disabled={remove.isPending} onClick={() => remove.mutate()}>
        {t("removeMember")}
      </button>
    </div>
  );
}

function HandoverPanel({
  member,
  onDone,
  onHandedOver,
}: {
  member: Member;
  onDone: () => void;
  onHandedOver: (result: MemberHandedOver) => void;
}) {
  const { t } = useI18n();
  const client = useQueryClient();
  const [keep, setKeep] = useState<"editor" | "viewer">("editor");
  const handover = useMutation({
    mutationFn: () =>
      api<MemberHandedOver>(`/v1/members/${encodeURIComponent(member.user_id)}/handover`, {
        body: { your_role: keep },
      }),
    onSuccess: (result) => {
      client.invalidateQueries({ queryKey: ["members"] });
      onHandedOver(result);
    },
  });
  const name = memberName(member);
  return (
    <div className="note" role="alertdialog" aria-label={t("handoverTitle", { name })}>
      <div className="grow">
        <p>
          <strong>{t("handoverTitle", { name })}</strong>
        </p>
        <p>{t("handoverWarn", { name })}</p>
        <div className="field">
          <label className="l" htmlFor="h-keep">{t("handoverKeep")}</label>
          <select id="h-keep" className="in" value={keep} onChange={(e) => setKeep(e.target.value as "editor" | "viewer")}>
            <option value="editor">{t("roleEditor")}</option>
            <option value="viewer">{t("roleViewer")}</option>
          </select>
        </div>
        <ErrorNote error={handover.error} />
      </div>
      <button className="btn sm" onClick={onDone}>{t("cancel")}</button>
      <button className="btn sm pri" disabled={handover.isPending} onClick={() => handover.mutate()}>
        {t("handover")}
      </button>
    </div>
  );
}

function MemberRow({
  member,
  isSystemAdmin,
  onHandedOver,
}: {
  member: Member;
  isSystemAdmin: boolean;
  onHandedOver: (result: MemberHandedOver) => void;
}) {
  const { t } = useI18n();
  const client = useQueryClient();
  const [open, setOpen] = useState<"remove" | "handover" | null>(null);
  const changeRole = useMutation({
    mutationFn: (role: MemberRole) =>
      api<Member>(`/v1/members/${encodeURIComponent(member.user_id)}`, { method: "PATCH", body: { role } }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["members"] }),
  });
  const resend = useMutation({
    mutationFn: () => api<unknown>(`/v1/members/${encodeURIComponent(member.user_id)}/invitation`, { method: "POST" }),
  });
  // A system admin's org role is changed only by another system admin.
  const locked = member.is_you || (member.system_admin && !isSystemAdmin);
  const name = memberName(member);
  return (
    <div className="item">
      <div className="t">
        <strong>{name}</strong>{" "}
        {member.is_you && <span className="badge mut">{t("you")}</span>}{" "}
        {member.system_admin && <span className="badge part">{t("systemAdmin")}</span>}{" "}
        {member.state !== "active" && <span className="badge need">{t("notActive")}</span>}
        {member.email && member.email !== name && (
          <small>
            <span className="ltr">{member.email}</span>
          </small>
        )}
        {member.is_you && <small>{t("ownRoleHint")}</small>}
        {resend.isSuccess && <small role="status">{t("inviteResent")}</small>}
        <ErrorNote error={changeRole.error ?? resend.error} />
        {open === "remove" && <RemovePanel member={member} onDone={() => setOpen(null)} />}
        {open === "handover" && (
          <HandoverPanel member={member} onDone={() => setOpen(null)} onHandedOver={onHandedOver} />
        )}
      </div>
      <div className="row">
        <select
          className="in"
          aria-label={t("role") + ": " + name}
          value={member.role}
          disabled={locked || changeRole.isPending}
          onChange={(e) => changeRole.mutate(e.target.value as MemberRole)}
        >
          {ROLES.map((r) => (
            <option key={r} value={r}>{t(ROLE_KEY[r])}</option>
          ))}
        </select>
        {!member.is_you && (
          <>
            <button className="btn sm" disabled={resend.isPending} onClick={() => resend.mutate()}>
              {t("resendInvite")}
            </button>
            {member.state === "active" && (
              <button className="btn sm" onClick={() => setOpen(open === "handover" ? null : "handover")}>
                {t("handover")}
              </button>
            )}
            <button
              className="btn sm danger"
              disabled={locked}
              onClick={() => setOpen(open === "remove" ? null : "remove")}
            >
              {t("removeMember")}
            </button>
          </>
        )}
      </div>
    </div>
  );
}

/** People the org's own directory created on their first sign-in, with
 * no role yet: an admin gives them one here. Shown only when there are
 * some. */
function WaitingForRole() {
  const { t } = useI18n();
  const client = useQueryClient();
  const waiting = useQuery({
    queryKey: ["members-without-access"],
    queryFn: () => api<Member[]>("/v1/members/without-access"),
    retry: false,
  });
  const [chosen, setChosen] = useState<Record<string, MemberRole>>({});
  const [given, setGiven] = useState<Member | null>(null);
  const give = useMutation({
    mutationFn: ({ id, role }: { id: string; role: MemberRole }) =>
      api<Member>(`/v1/members/without-access/${encodeURIComponent(id)}`, { method: "POST", body: { role } }),
    onSuccess: (member) => {
      setGiven(member);
      void client.invalidateQueries({ queryKey: ["members"] });
      void client.invalidateQueries({ queryKey: ["members-without-access"] });
    },
  });
  if (!waiting.data?.length && !given) return null;
  return (
    <section className="panel">
      <h2>{t("waitingTitle")}</h2>
      <p className="muted">{t("waitingHint")}</p>
      <ErrorNote error={give.error} />
      {given && (
        <p className="muted" role="status">
          {t("waitingGiven", { name: memberName(given), role: t(ROLE_KEY[given.role]) })}
        </p>
      )}
      <div className="list">
        {(waiting.data ?? []).map((m) => {
          const role = chosen[m.user_id] ?? "viewer";
          return (
            <div className="item" key={m.user_id}>
              <div className="t">
                <span>{memberName(m)}</span>
                {m.email && m.email !== memberName(m) && <small dir="ltr">{m.email}</small>}
              </div>
              <div className="row">
                <select
                  className="in"
                  aria-label={t("role") + ": " + memberName(m)}
                  value={role}
                  onChange={(e) => setChosen({ ...chosen, [m.user_id]: e.target.value as MemberRole })}
                >
                  {ROLES.map((r) => (
                    <option key={r} value={r}>
                      {t(ROLE_KEY[r])}
                    </option>
                  ))}
                </select>
                <button
                  className="btn sm pri"
                  disabled={give.isPending}
                  onClick={() => give.mutate({ id: m.user_id, role })}
                >
                  {t("waitingGive")}
                </button>
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}

export function Members() {
  const { t } = useI18n();
  const session = useSession();
  const members = useQuery({ queryKey: ["members"], queryFn: () => api<Member[]>("/v1/members"), retry: false });
  const [inviting, setInviting] = useState(false);
  const [handedOver, setHandedOver] = useState<MemberHandedOver | null>(null);
  const notConfigured = members.error instanceof ApiError && members.error.status === 501;
  const isSystemAdmin = Boolean(session.me?.system_admin);
  return (
    <div className="wrap">
      <PageHead title={t("membersTitle")} sub={t("membersSub")}>
        {!notConfigured && !inviting && !handedOver && (
          <button className="btn pri" onClick={() => setInviting(true)}>{t("invite")}</button>
        )}
      </PageHead>
      {handedOver && (
        <div className="note" role="status">
          <span className="grow">
            {t("handedOver", {
              name: memberName(handedOver.new_admin),
              role: t(ROLE_KEY[handedOver.you.role]),
            })}
          </span>
          <button className="btn sm pri" onClick={async () => signOut(await loadConfig())}>
            {t("signInAgain")}
          </button>
        </div>
      )}
      {inviting && <InviteForm onDone={() => setInviting(false)} />}
      {notConfigured ? (
        <div className="note" role="status">
          <span className="grow">{t("membersNotConfigured")}</span>
        </div>
      ) : (
        <ErrorNote error={members.error} onRetry={() => members.refetch()} />
      )}
      {!notConfigured && (
        <section className="panel">
          <p className="muted">{t("roleNowApplies")}</p>
          {members.isLoading ? (
            <Loading />
          ) : members.data?.length ? (
            <div className="list">
              {members.data.map((m) => (
                <MemberRow
                  key={m.user_id}
                  member={m}
                  isSystemAdmin={isSystemAdmin}
                  onHandedOver={setHandedOver}
                />
              ))}
            </div>
          ) : (
            <p className="empty">{t("noMembers")}</p>
          )}
        </section>
      )}
      {!notConfigured && <WaitingForRole />}
      <OrgApiKeys />
    </div>
  );
}
