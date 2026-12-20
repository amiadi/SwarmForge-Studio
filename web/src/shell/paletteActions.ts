// What the search (⌘K) offers besides pages and swarms: actions, by what
// the person may do. Everyone gets new run and switching space; an org
// admin gets inviting; a system admin gets the system area's tasks, which
// also switch admin mode on (opening a system page does that).
import type { Key } from "../lib/i18n";
import type { Space } from "../lib/types";

export interface Action {
  label: Key | { key: Key; vars: Record<string, string> };
  hint: Key;
  /** A page to open, or a named effect the palette runs. */
  to?: string;
  effect?: "adminOn" | "adminOff" | "themeDark" | "themeLight" | "language" | { space: string };
}

export function paletteActions(opts: {
  canEdit: boolean;
  isAdmin: boolean;
  isPersonal: boolean;
  systemAdmin: boolean;
  adminMode: boolean;
  spaces: Space[];
  currentSpace: string | undefined;
  spaceName: (space: Space) => string;
}): Action[] {
  const actions: Action[] = [];
  if (opts.canEdit) actions.push({ label: "palNewRun", hint: "palActions", to: "/runs/new" });
  if (opts.isAdmin && !opts.isPersonal) actions.push({ label: "palInvite", hint: "palActions", to: "/members" });
  for (const space of opts.spaces) {
    if (space.id === opts.currentSpace) continue;
    actions.push({ label: { key: "palSwitchTo", vars: { space: opts.spaceName(space) } }, hint: "palSpaces", effect: { space: space.id } });
  }
  if (opts.systemAdmin) {
    actions.push(
      opts.adminMode
        ? { label: "palAdminOff", hint: "palSystem", effect: "adminOff" }
        : { label: "palAdminOn", hint: "palSystem", effect: "adminOn" },
      { label: "palHealth", hint: "palSystem", to: "/system" },
      { label: "palOrgs", hint: "palSystem", to: "/system/orgs" },
      { label: "palAlerts", hint: "palSystem", to: "/system/monitoring" },
      { label: "palStuck", hint: "palSystem", to: "/system/workflows" },
      { label: "palFailed", hint: "palSystem", to: "/system/workflows?status=failed" },
      { label: "palMailSetup", hint: "palSystem", to: "/system/mail" },
      { label: "palAddAddress", hint: "palSystem", to: "/system/deployment" },
      { label: "palVersions", hint: "palSystem", to: "/system/deployment" },
    );
  }
  actions.push(
    { label: "palThemeDark", hint: "palActions", effect: "themeDark" },
    { label: "palThemeLight", hint: "palActions", effect: "themeLight" },
    { label: "palLanguage", hint: "palActions", effect: "language" },
  );
  return actions;
}
