// What a model wrote, shown readably: the common Markdown it uses
// (headings, lists, code, quotes, tables, bold, italic, links), with each
// block set right-to-left or left-to-right by the language it is in.
// Built from React elements only, so nothing in the text runs as HTML.
import type { ReactNode } from "react";

export type Dir = "rtl" | "ltr";

const RTL = /[\u0590-\u05FF\u0600-\u06FF\u0700-\u074F\uFB1D-\uFDFF\uFE70-\uFEFF]/g;
const LTR = /[A-Za-z\u00C0-\u024F\u0370-\u03FF\u0400-\u04FF]/g;
const RTL_ONE = new RegExp(RTL.source);

/** The direction of a block of text. Clearly Hebrew or Arabic text (at
 * least 60% of its letters) is right to left and clearly Latin text (at
 * most 20%) is left to right; anything more mixed, such as a Hebrew
 * sentence with English names in it, follows its first letter, as a
 * reader would. Text with no letters at all (numbers, symbols) follows
 * `fallback`. */
export function textDir(text: string, fallback: Dir = "ltr"): Dir {
  const rtl = text.match(RTL)?.length ?? 0;
  const ltr = text.match(LTR)?.length ?? 0;
  if (!rtl && !ltr) return fallback;
  const share = rtl / (rtl + ltr);
  if (share >= 0.6) return "rtl";
  if (share <= 0.2) return "ltr";
  const first = text.search(new RegExp(`${RTL.source}|${LTR.source}`));
  return RTL_ONE.test(text[first]) ? "rtl" : "ltr";
}

export type Block =
  | { kind: "heading"; level: number; text: string }
  | { kind: "para"; lines: string[] }
  | { kind: "list"; ordered: boolean; start: number; items: string[] }
  | { kind: "quote"; lines: string[] }
  | { kind: "code"; lang: string; text: string }
  | { kind: "table"; head: string[]; rows: string[][] }
  | { kind: "rule" };

const HEADING = /^(#{1,6})\s+(.*?)\s*#*\s*$/;
const BULLET = /^\s*[-*+•]\s+(.*)$/;
const NUMBERED = /^\s*(\d+)[.)]\s+(.*)$/;
const FENCE = /^\s*(```|~~~)\s*([\w+-]*)\s*$/;
const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/;
const TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

function cells(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((c) => c.trim());
}

/** Splits text into blocks. Anything it doesn't recognise is a paragraph. */
export function parseBlocks(text: string): Block[] {
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  const blocks: Block[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i++;
      continue;
    }
    const fence = line.match(FENCE);
    if (fence) {
      const body: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith(fence[1])) body.push(lines[i++]);
      i++; // the closing fence, or the end
      blocks.push({ kind: "code", lang: fence[2], text: body.join("\n") });
      continue;
    }
    const heading = line.match(HEADING);
    if (heading) {
      blocks.push({ kind: "heading", level: heading[1].length, text: heading[2] });
      i++;
      continue;
    }
    if (RULE.test(line)) {
      blocks.push({ kind: "rule" });
      i++;
      continue;
    }
    if (line.includes("|") && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1])) {
      const head = cells(line);
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) rows.push(cells(lines[i++]));
      blocks.push({ kind: "table", head, rows });
      continue;
    }
    if (/^\s*>/.test(line)) {
      const quoted: string[] = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) quoted.push(lines[i++].replace(/^\s*>\s?/, ""));
      blocks.push({ kind: "quote", lines: quoted });
      continue;
    }
    const bullet = line.match(BULLET);
    const numbered = line.match(NUMBERED);
    if (bullet || numbered) {
      const ordered = !bullet;
      const items: string[] = [];
      const start = numbered ? Number(numbered[1]) : 1;
      while (i < lines.length) {
        const m = ordered ? lines[i].match(NUMBERED) : lines[i].match(BULLET);
        if (m) {
          items.push(ordered ? m[2] : m[1]);
          i++;
        } else if (lines[i].trim() && /^\s{2,}/.test(lines[i]) && items.length) {
          items[items.length - 1] += " " + lines[i].trim(); // a wrapped item
          i++;
        } else break;
      }
      blocks.push({ kind: "list", ordered, start, items });
      continue;
    }
    const para: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !FENCE.test(lines[i]) &&
      !HEADING.test(lines[i]) &&
      !BULLET.test(lines[i]) &&
      !NUMBERED.test(lines[i]) &&
      !/^\s*>/.test(lines[i])
    ) {
      para.push(lines[i++]);
    }
    blocks.push({ kind: "para", lines: para });
  }
  return blocks;
}

const INLINE = /(`[^`]+`)|(\*\*[^*]+\*\*|__[^_]+__)|(\*[^*\s][^*]*\*|_[^_\s][^_]*_)|(\[[^\]]+\]\(https?:\/\/[^)\s]+\))/;

/** Bold, italic, inline code and http(s) links inside one line. */
export function inline(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  let rest = text;
  let k = 0;
  while (rest) {
    const m = rest.match(INLINE);
    if (!m || m.index === undefined) {
      out.push(rest);
      break;
    }
    if (m.index) out.push(rest.slice(0, m.index));
    const token = m[0];
    if (m[1]) {
      out.push(<code key={k++} dir="ltr">{token.slice(1, -1)}</code>);
    } else if (m[2]) {
      out.push(<strong key={k++}>{inline(token.slice(2, -2))}</strong>);
    } else if (m[3]) {
      out.push(<em key={k++}>{inline(token.slice(1, -1))}</em>);
    } else {
      const link = token.match(/^\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)$/);
      out.push(
        link ? (
          <a key={k++} href={link[2]} target="_blank" rel="noopener noreferrer">
            {link[1]}
          </a>
        ) : (
          token
        ),
      );
    }
    rest = rest.slice(m.index + token.length);
  }
  return out;
}

function lines(list: string[]): ReactNode[] {
  return list.flatMap((l, n) => (n ? [<br key={`br${n}`} />, ...inline(l)] : inline(l)));
}

/** Text a model wrote, as formatted blocks, each in its own direction.
 * `fallback` is the direction for a block with no letters. */
export function RichText({ text, fallback = "ltr" }: { text: string; fallback?: Dir }) {
  const blocks = parseBlocks(text);
  return (
    <div className="rich">
      {blocks.map((b, n) => {
        switch (b.kind) {
          case "heading": {
            const Tag = (b.level <= 2 ? "h3" : "h4") as "h3" | "h4";
            return <Tag key={n} dir={textDir(b.text, fallback)}>{inline(b.text)}</Tag>;
          }
          case "para":
            return <p key={n} dir={textDir(b.lines.join(" "), fallback)}>{lines(b.lines)}</p>;
          case "quote":
            return (
              <blockquote key={n} dir={textDir(b.lines.join(" "), fallback)}>
                {lines(b.lines)}
              </blockquote>
            );
          case "list": {
            const dir = textDir(b.items.join(" "), fallback);
            const items = b.items.map((item, j) => (
              <li key={j} dir={textDir(item, dir)}>{inline(item)}</li>
            ));
            return b.ordered ? (
              <ol key={n} dir={dir} start={b.start}>{items}</ol>
            ) : (
              <ul key={n} dir={dir}>{items}</ul>
            );
          }
          case "code":
            return (
              <pre key={n} dir="ltr" className="code">
                <code>{b.text}</code>
              </pre>
            );
          case "table": {
            const dir = textDir([...b.head, ...b.rows.flat()].join(" "), fallback);
            return (
              <div key={n} className="tablewrap">
                <table dir={dir}>
                  <thead>
                    <tr>{b.head.map((c, j) => <th key={j}>{inline(c)}</th>)}</tr>
                  </thead>
                  <tbody>
                    {b.rows.map((row, r) => (
                      <tr key={r}>{row.map((c, j) => <td key={j}>{inline(c)}</td>)}</tr>
                    ))}
                  </tbody>
                </table>
              </div>
            );
          }
          case "rule":
            return <hr key={n} />;
        }
      })}
    </div>
  );
}
