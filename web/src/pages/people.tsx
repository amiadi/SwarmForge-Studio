// Names for the user ids that teams and grants hold. Only an org admin
// may list the members (`GET /v1/members`); everyone else sees the ids,
// and their own as "you".
import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { Member } from "../lib/types";
import { memberName } from "./Members";

export interface People {
  members: Member[];
  name: (userId: string | null | undefined) => string;
}

export function usePeople(): People {
  const { t } = useI18n();
  const session = useSession();
  const enabled = session.isAdmin && !session.isPersonal;
  const list = useQuery({
    queryKey: ["members"],
    queryFn: () => api<Member[]>("/v1/members"),
    enabled,
    retry: false,
  });
  const members = (enabled && list.data) || [];
  const byId = new Map(members.map((m) => [m.user_id, m]));
  const me = session.me?.user_id;
  return {
    members,
    name: (userId) => {
      if (!userId) return "—";
      const found = byId.get(userId);
      const label = found ? memberName(found) : userId;
      return userId === me ? `${label} (${t("you")})` : label;
    },
  };
}

/** A person: a list of the org's members for an admin, otherwise a user
 * id typed in. */
export function PersonField({
  id,
  value,
  onChange,
  people,
  exclude = [],
}: {
  id: string;
  value: string;
  onChange: (userId: string) => void;
  people: People;
  exclude?: string[];
}) {
  const { t } = useI18n();
  if (people.members.length) {
    return (
      <select id={id} className="in" required value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">{t("pickPerson")}</option>
        {people.members
          .filter((m) => !exclude.includes(m.user_id))
          .map((m) => (
            <option key={m.user_id} value={m.user_id}>
              {memberName(m)}
            </option>
          ))}
      </select>
    );
  }
  return (
    <input
      id={id}
      className="in ltr"
      dir="ltr"
      required
      placeholder={t("userId")}
      value={value}
      onChange={(e) => onChange(e.target.value.trim())}
    />
  );
}
