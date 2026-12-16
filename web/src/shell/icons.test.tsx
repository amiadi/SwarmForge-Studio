import { render } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { Icon } from "./icons";

// An icon outside the side menu once drew at the browser's default size
// (300x150, filled black): every icon carries its own size and the
// stylesheet's line-drawing rule.
test("an icon has its own size and the shared icon class", () => {
  const { container } = render(<Icon name="chevron" />);
  const svg = container.querySelector("svg")!;
  expect(svg.getAttribute("class")).toBe("ic");
  expect(svg.getAttribute("width")).toBe("16");
  expect(svg.getAttribute("height")).toBe("16");
  const css = readFileSync("src/styles.css", "utf8");
  expect(css).toMatch(/\.ic \{[^}]*fill: none;[^}]*stroke: currentColor;/);
});
