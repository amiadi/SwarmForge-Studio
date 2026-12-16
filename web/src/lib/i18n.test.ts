import { S, translate } from "./i18n";

describe("translations", () => {
  it("has both languages for every line", () => {
    for (const [key, pair] of Object.entries(S)) {
      expect(pair, key).toHaveLength(2);
      expect(pair[0].trim(), `${key} he`).not.toBe("");
      expect(pair[1].trim(), `${key} en`).not.toBe("");
      // The same placeholders in both.
      const vars = (s: string) => [...s.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
      expect(vars(pair[0]), key).toEqual(vars(pair[1]));
    }
  });

  it("fills in placeholders", () => {
    expect(translate("en", "confirmDelete", { name: "Triage" })).toBe("Delete Triage?");
    expect(translate("he", "confirmDelete", { name: "Triage" })).toBe("למחוק את Triage?");
  });
});
