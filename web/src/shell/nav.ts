import type { Key } from "../lib/i18n";
import type { IconName } from "./icons";

export interface NavItem {
  to: string;
  label: Key;
  icon: IconName;
  group: "work" | "connections" | "org" | "system";
  /** Not built yet (a later PR of stage 3): listed, not clickable. */
  soon?: boolean;
  /** A page outside this interface (served by the API). */
  external?: boolean;
  adminOnly?: boolean;
  orgOnly?: boolean;
  systemOnly?: boolean;
  mobile?: boolean;
}

export const NAV: NavItem[] = [
  { to: "/", label: "navHome", icon: "home", group: "work", mobile: true },
  { to: "/swarms", label: "navSwarms", icon: "swarm", group: "work", mobile: true },
  { to: "/runs", label: "navRuns", icon: "run", group: "work", mobile: true },
  { to: "/keys", label: "navKeys", icon: "key", group: "connections" },
  { to: "/connections", label: "navConnections", icon: "plug", group: "connections", mobile: true },
  { to: "/mail", label: "navMail", icon: "mail", group: "connections" },
  { to: "/teams", label: "navTeams", icon: "users", group: "org", orgOnly: true },
  { to: "/members", label: "navMembers", icon: "users", group: "org", adminOnly: true, orgOnly: true },
  { to: "/sign-in", label: "navSignIn", icon: "lock", group: "org", adminOnly: true, orgOnly: true },
  { to: "/policy", label: "navPolicy", icon: "shield", group: "org", adminOnly: true, orgOnly: true },
  { to: "/audit", label: "navAudit", icon: "list", group: "org", adminOnly: true, orgOnly: true },
  {
    to: "/admin/deployment",
    label: "navDeployment",
    icon: "gear",
    group: "system",
    external: true,
    systemOnly: true,
  },
];

export const GROUPS: { id: NavItem["group"]; label: Key }[] = [
  { id: "work", label: "grpWork" },
  { id: "connections", label: "grpConnections" },
  { id: "org", label: "grpOrg" },
  { id: "system", label: "grpSystem" },
];

export function visibleNav(opts: { isAdmin: boolean; isPersonal: boolean; systemAdmin: boolean }): NavItem[] {
  return NAV.filter(
    (item) =>
      (!item.adminOnly || opts.isAdmin) &&
      (!item.orgOnly || !opts.isPersonal) &&
      (!item.systemOnly || opts.systemAdmin),
  );
}
