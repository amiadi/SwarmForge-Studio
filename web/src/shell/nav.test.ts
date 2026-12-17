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
      "/teams",
    ]);
  });

  it("shows an org admin the org pages", () => {
    expect(paths({ isAdmin: true, isPersonal: false, systemAdmin: false })).toContain("/members");
  });

  it("has no org pages in the personal space", () => {
    expect(paths({ isAdmin: true, isPersonal: true, systemAdmin: false })).not.toContain("/members");
  });

  it("shows the deployment page to the system admin only", () => {
    expect(paths({ isAdmin: false, isPersonal: false, systemAdmin: true })).toContain("/admin/deployment");
    expect(paths({ isAdmin: true, isPersonal: false, systemAdmin: false })).not.toContain("/admin/deployment");
  });
});
