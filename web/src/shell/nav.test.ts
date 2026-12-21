import { visibleNav } from "./nav";

const paths = (opts: Parameters<typeof visibleNav>[0]) => visibleNav(opts).map((i) => i.to);

describe("visibleNav", () => {
  it("shows a member the work pages only", () => {
    expect(paths({ isAdmin: false, isPersonal: false, systemAdmin: false })).toEqual([
      "/",
      "/swarms",
      "/runs",
      "/keys",
      "/connections",
      "/mail",
      "/collab",
      "/teams",
    ]);
  });

  it("shows an org admin the org pages", () => {
    expect(paths({ isAdmin: true, isPersonal: false, systemAdmin: false })).toContain("/members");
  });

  it("has no org pages in the personal space", () => {
    expect(paths({ isAdmin: true, isPersonal: true, systemAdmin: false })).not.toContain("/members");
  });

  it("shows the system area to a system admin in admin mode only", () => {
    expect(paths({ isAdmin: false, isPersonal: false, systemAdmin: true, adminMode: true })).toContain("/system");
    expect(paths({ isAdmin: false, isPersonal: false, systemAdmin: true, adminMode: false })).not.toContain("/system");
    // The switch alone gives nothing to someone who isn't a system admin.
    expect(paths({ isAdmin: true, isPersonal: false, systemAdmin: false, adminMode: true })).not.toContain("/system");
  });

  it("no longer links to the old deployment page", () => {
    const all = paths({ isAdmin: true, isPersonal: false, systemAdmin: true, adminMode: true });
    expect(all).not.toContain("/admin/deployment");
    expect(all).toContain("/system/deployment");
  });
});
