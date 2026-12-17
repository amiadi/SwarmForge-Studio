import { describe, expect, it } from "vitest";
import { atLeast, levelOf, roleLevel } from "./access";

describe("swarm levels", () => {
  it("orders view < run < edit < own", () => {
    expect(atLeast("own", "edit")).toBe(true);
    expect(atLeast("run", "run")).toBe(true);
    expect(atLeast("view", "run")).toBe(false);
    expect(atLeast(null, "view")).toBe(false);
  });
  it("falls back to the role on a server without levels", () => {
    expect(levelOf({}, "edit")).toBe("edit");
    expect(levelOf({ my_access: null }, "edit")).toBe(null);
    expect(levelOf({ my_access: "run" }, "own")).toBe("run");
    expect(roleLevel(true, false)).toBe("edit");
    expect(roleLevel(false, false)).toBe("view");
  });
});
