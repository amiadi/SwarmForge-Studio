// Who is signed in and which space (org or personal) they're acting in.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useMemo, useState } from "react";
import type { ReactNode } from "react";
import { api, currentSpace, setCurrentSpace } from "./api";
import { idClaims } from "./auth";
import type { Me, Space } from "./types";

interface Session {
  space: string | null; // null: the user's home space (no header)
  setSpace: (id: string) => void;
  spaces: Space[];
  current: Space | undefined;
  me: Me | undefined;
  displayName: string;
  canEdit: boolean;
  isAdmin: boolean;
  isPersonal: boolean;
  loading: boolean;
  error: unknown;
}

const Ctx = createContext<Session | null>(null);

const RANK: Record<string, number> = { viewer: 1, editor: 2, admin: 3 };

export function hasRole(roles: string[], needed: "viewer" | "editor" | "admin"): boolean {
  return roles.some((r) => (RANK[r] ?? 0) >= RANK[needed]);
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const client = useQueryClient();
  const [space, setSpaceState] = useState<string | null>(currentSpace);
  const spacesQuery = useQuery({ queryKey: ["spaces"], queryFn: () => api<Space[]>("/v1/me/orgs") });
  const meQuery = useQuery({
    queryKey: ["me", space],
    queryFn: () => api<Me>("/v1/me"),
    retry: false,
  });
  const setSpace = useCallback(
    (id: string) => {
      const spaces = spacesQuery.data ?? [];
      const home = spaces.find((s) => s.home);
      // The home space needs no header; any other is named.
      const next = home && home.id === id ? null : id;
      setCurrentSpace(next);
      setSpaceState(next);
      client.removeQueries({ predicate: (q) => q.queryKey[0] !== "spaces" });
    },
    [client, spacesQuery.data],
  );
  const value = useMemo<Session>(() => {
    const spaces = spacesQuery.data ?? [];
    const current = space ? spaces.find((s) => s.id === space) : spaces.find((s) => s.home);
    const me = meQuery.data;
    const claims = idClaims();
    const isPersonal = Boolean(current?.personal) || Boolean(me?.org_id?.startsWith("personal:"));
    const roles = me?.roles ?? current?.roles ?? [];
    return {
      space,
      setSpace,
      spaces,
      current,
      me,
      displayName:
        claims.given_name || claims.name || claims.preferred_username || claims.email || "",
      // In the personal space the user runs everything themselves.
      canEdit: isPersonal || hasRole(roles, "editor"),
      isAdmin: isPersonal || hasRole(roles, "admin"),
      isPersonal,
      loading: spacesQuery.isLoading || meQuery.isLoading,
      error: meQuery.error ?? spacesQuery.error,
    };
  }, [space, setSpace, spacesQuery.data, spacesQuery.isLoading, spacesQuery.error, meQuery.data, meQuery.isLoading, meQuery.error]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useSession(): Session {
  const value = useContext(Ctx);
  if (!value) throw new Error("useSession outside SessionProvider");
  return value;
}
