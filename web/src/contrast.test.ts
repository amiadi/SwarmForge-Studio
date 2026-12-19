import { readFileSync } from "node:fs";

// The design language's promise (styles.css, top): every text color meets
// WCAG AA on the surfaces it sits on, in light and dark, the borders of
// fields and buttons meet 3:1, and text stays readable on glass whatever
// passes beneath it. A color change that breaks this fails here.
const css = readFileSync("src/styles.css", "utf8");
const root = css.slice(css.indexOf(":root {"), css.indexOf("}", css.indexOf(":root {")));

type RGB = [number, number, number];
function hex(h: string): RGB {
  const v = h.length === 4 ? h.slice(1).split("").map((c) => c + c).join("") : h.slice(1);
  return [0, 2, 4].map((i) => parseInt(v.slice(i, i + 2), 16) / 255) as RGB;
}
function token(name: string): [RGB, RGB] {
  const m = root.match(new RegExp(`--${name}: light-dark\\((#[0-9a-f]{3,6}), (#[0-9a-f]{3,6})\\)`, "i"));
  if (!m) throw new Error(`--${name} is not a light-dark() pair of hex colors`);
  return [hex(m[1]), hex(m[2])];
}
const lin = (c: number) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
const lum = ([r, g, b]: RGB) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
function ratio(a: RGB, b: RGB): number {
  const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}
const over = (top: RGB, under: RGB, alpha: number): RGB => top.map((c, i) => alpha * c + (1 - alpha) * under[i]) as RGB;

const modes = [0, 1] as const;
const name = (m: number) => (m ? "dark" : "light");

test.each(["ink", "mut", "sink", "acc"])("text --%s meets 4.5:1 on every surface", (text) => {
  for (const m of modes) {
    for (const surface of ["bg", "panel", "soft", "side", "amb1", "amb2"]) {
      expect(ratio(token(text)[m], token(surface)[m]), `${name(m)} on --${surface}`).toBeGreaterThanOrEqual(4.5);
    }
  }
});

test.each([
  ["okt", "okb"],
  ["ptt", "ptb"],
  ["ndt", "ndb"],
  ["int", "inb"],
  ["acci", "acc"],
])("status text --%s meets 4.5:1 on --%s", (text, surface) => {
  for (const m of modes) expect(ratio(token(text)[m], token(surface)[m]), name(m)).toBeGreaterThanOrEqual(4.5);
});

test("field and button borders meet 3:1 (WCAG 1.4.11)", () => {
  for (const m of modes) {
    for (const surface of ["bg", "panel"]) {
      expect(ratio(token("edge")[m], token(surface)[m]), `${name(m)} on --${surface}`).toBeGreaterThanOrEqual(3);
    }
  }
});

test("text on glass meets 4.5:1 over the worst content beneath, without counting the blur", () => {
  const m = root.match(/--glass: light-dark\(rgb\((\d+) (\d+) (\d+) \/ ([\d.]+)\), rgb\((\d+) (\d+) (\d+) \/ ([\d.]+)\)\)/);
  expect(m).not.toBeNull();
  const glass: [RGB, RGB] = [
    [+m![1] / 255, +m![2] / 255, +m![3] / 255],
    [+m![5] / 255, +m![6] / 255, +m![7] / 255],
  ];
  const alpha = [+m![4], +m![8]];
  for (const mode of modes) {
    for (const beneath of ["ink", "acc", "bg"]) {
      const surface = over(glass[mode], token(beneath)[mode], alpha[mode]);
      for (const text of ["ink", "mut"]) {
        expect(ratio(token(text)[mode], surface), `${name(mode)} --${text} over --${beneath}`).toBeGreaterThanOrEqual(4.5);
      }
    }
  }
});

test("glass turns solid when the user or the device asks", () => {
  expect(css).toMatch(/:root:not\(\[data-transparency="off"\]\) \.glass \{/);
  expect(css).toMatch(/@media \(prefers-reduced-transparency: reduce\), \(prefers-contrast: more\) \{\s*\.glass \{ background: var\(--panel\) !important;/);
});
