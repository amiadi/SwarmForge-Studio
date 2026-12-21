import type { Key } from "../lib/i18n";
import type { IconName } from "./icons";

export interface NavItem {
  to: string;
  label: Key;
  /** Shown instead of `label`: a name that isn't one of the interface's
   * own words (a connected tool, "Confluence"). */
  text?: string;
  icon: IconName;
  group: "work" | "connections" | "collab" | "org" | "system";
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
  // The collaboration tools: this entry, then one per connected tool
  // (collabNav, added by the side menu once it knows them).
  { to: "/collab", label: "navCollab", icon: "grid", group: "collab" },
  { to: "/teams", label: "navTeams", icon: "users", group: "org", orgOnly: true },
  { to: "/members", label: "navMembers", icon: "users", group: "org", adminOnly: true, orgOnly: true },
  { to: "/sign-in", label: "navSignIn", icon: "lock", group: "org", adminOnly: true, orgOnly: true },
  { to: "/policy", label: "navPolicy", icon: "shield", group: "org", adminOnly: true, orgOnly: true },
  { to: "/audit", label: "navAudit", icon: "list", group: "org", adminOnly: true, orgOnly: true },
  // The system area: shown only to system admins, and only in admin mode.
  { to: "/system", label: "sysNavOverview", icon: "pulse", group: "system", systemOnly: true },
  { to: "/system/orgs", label: "sysNavOrgs", icon: "building", group: "system", systemOnly: true },
  { to: "/system/identity", label: "sysNavIdentity", icon: "lock", group: "system", systemOnly: true },
  { to: "/system/admins", label: "sysNavAdmins", icon: "shield", group: "system", systemOnly: true },
  { to: "/system/mail", label: "sysNavMail", icon: "mail", group: "system", systemOnly: true },
  { to: "/system/monitoring", label: "sysNavMonitoring", icon: "chart", group: "system", systemOnly: true },
  { to: "/system/workflows", label: "sysNavWorkflows", icon: "flow", group: "system", systemOnly: true },
  { to: "/system/integrations", label: "sysNavIntegrations", icon: "puzzle", group: "system", systemOnly: true },
  { to: "/system/deployment", label: "sysNavDeployment", icon: "server", group: "system", systemOnly: true },
];

export const GROUPS: { id: NavItem["group"]; label: Key }[] = [
  { id: "work", label: "grpWork" },
  { id: "connections", label: "grpConnections" },
  { id: "collab", label: "grpCollab" },
  { id: "org", label: "grpOrg" },
  { id: "system", label: "grpSystem" },
];

/** The menu for this person. The system group needs a system admin who
 * switched to admin mode (system/adminMode.ts), so the everyday menu stays
 * the same for everyone and the system's powers are a deliberate step. */
export function visibleNav(opts: {
  isAdmin: boolean;
  isPersonal: boolean;
  systemAdmin: boolean;
  adminMode?: boolean;
}): NavItem[] {
  return NAV.filter(
    (item) =>
      (!item.adminOnly || opts.isAdmin) &&
      (!item.orgOnly || !opts.isPersonal) &&
      (!item.systemOnly || (opts.systemAdmin && Boolean(opts.adminMode))),
  );
}

/** One menu entry per connected collaboration tool, after "All tools". */
export function collabNav(tools: { id: string; name: string; connected: boolean; layout: string }[]): NavItem[] {
  const icon: Record<string, IconName> = { docs: "book", chat: "chat", issues: "ticket", mail: "inbox", code: "code" };
  return tools
    .filter((tool) => tool.connected)
    .map((tool) => ({
      to: `/collab/${tool.id}`,
      label: "navCollab",
      text: tool.name,
      icon: icon[tool.layout] ?? "grid",
      group: "collab",
    }));
}
