// Admin mode: a system admin's switch between their everyday view and the
// system area (/app/system). It only changes what the interface shows;
// the API checks the system_admin role on every call either way.
const KEY = "sf.adminMode";

export function loadAdminMode(): boolean {
  return localStorage.getItem(KEY) === "on";
}

export function saveAdminMode(on: boolean): void {
  if (on) localStorage.setItem(KEY, "on");
  else localStorage.removeItem(KEY);
}

export function isSystemPath(pathname: string): boolean {
  return pathname === "/system" || pathname.startsWith("/system/");
}
