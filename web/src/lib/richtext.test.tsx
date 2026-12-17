import { render, screen } from "@testing-library/react";
import { parseBlocks, RichText, textDir } from "./richtext";

describe("textDir", () => {
  it("goes by most of the letters", () => {
    expect(textDir("שלום עולם")).toBe("rtl");
    expect(textDir("Hello world")).toBe("ltr");
    expect(textDir("המודל llama3.2 ענה מהר")).toBe("rtl");
    expect(textDir("Use the כלי tool here")).toBe("ltr");
    expect(textDir("12:30 — 42", "rtl")).toBe("rtl");
  });
});

describe("parseBlocks", () => {
  it("finds headings, lists, code, quotes and tables", () => {
    const blocks = parseBlocks(
      [
        "## Summary",
        "First line",
        "second line",
        "",
        "- one",
        "- two",
        "",
        "3. three",
        "4. four",
        "",
        "```python",
        "print('hi')",
        "```",
        "> said",
        "",
        "| a | b |",
        "|---|---|",
        "| 1 | 2 |",
        "---",
      ].join("\n"),
    );
    expect(blocks.map((b) => b.kind)).toEqual(["heading", "para", "list", "list", "code", "quote", "table", "rule"]);
    expect(blocks[1]).toEqual({ kind: "para", lines: ["First line", "second line"] });
    expect(blocks[3]).toMatchObject({ ordered: true, start: 3, items: ["three", "four"] });
    expect(blocks[4]).toEqual({ kind: "code", lang: "python", text: "print('hi')" });
    expect(blocks[6]).toEqual({ kind: "table", head: ["a", "b"], rows: [["1", "2"]] });
  });
});

describe("textDir", () => {
  it("follows the language of the text", () => {
    expect(textDir("הכל עבר בהצלחה")).toBe("rtl");
    expect(textDir("All good")).toBe("ltr");
    expect(textDir("123 / 456", "rtl")).toBe("rtl");
  });

  it("sets mixed text by its first letter", () => {
    // More Latin letters than Hebrew ones, but it's a Hebrew sentence.
    expect(textDir("ברוכים הבאים ל-SwarmForge Studio!")).toBe("rtl");
    expect(textDir("Welcome to SwarmForge, אמי")).toBe("ltr");
  });

  it("keeps clear majorities whatever comes first", () => {
    expect(textDir("SwarmForge היא מערכת לניהול סוכנים")).toBe("rtl");
    expect(textDir("The word שלום means peace in Hebrew")).toBe("ltr");
  });
});

describe("RichText", () => {
  it("sets each block's direction by its language", () => {
    const { container } = render(<RichText text={"## תוצאה\n\nהכל עבר.\n\nAll good, **done**."} />);
    const [h, he, en] = Array.from(container.querySelectorAll("h3, p"));
    expect(h).toHaveAttribute("dir", "rtl");
    expect(he).toHaveAttribute("dir", "rtl");
    expect(en).toHaveAttribute("dir", "ltr");
    expect(screen.getByText("done").tagName).toBe("STRONG");
  });

  it("never turns the text into HTML", () => {
    const { container } = render(<RichText text={'<img src=x onerror="alert(1)"> [x](javascript:alert(1))'} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("a")).toBeNull();
    expect(container.textContent).toContain("<img");
  });

  it("links only http and https addresses, in a new tab", () => {
    render(<RichText text="See [the docs](https://example.com/a)." />);
    const link = screen.getByRole("link", { name: "the docs" });
    expect(link).toHaveAttribute("href", "https://example.com/a");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
  });
});
