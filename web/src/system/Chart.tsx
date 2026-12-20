// A day-by-day bar chart for the system overview: thin bars from a common
// baseline, an optional "failed" part at the foot of each bar, a tooltip
// on hover or focus, and the same numbers as a table for anyone who
// can't read the bars. Plain SVG: no chart library.
import { useState } from "react";
import { useI18n } from "../lib/i18n";
import type { StatDay } from "./types";

const HEIGHT = 120;
const BAR = 14;
const GAP = 6;

export function formatNumber(value: number, lang: string): string {
  return new Intl.NumberFormat(lang === "he" ? "he-IL" : "en-GB", {
    notation: value >= 100_000 ? "compact" : "standard",
    maximumFractionDigits: 1,
  }).format(value);
}

export function formatMoney(value: number, lang: string): string {
  return new Intl.NumberFormat(lang === "he" ? "he-IL" : "en-GB", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: value < 10 ? 2 : 0,
  }).format(value);
}

function shortDay(day: string, lang: string): string {
  const date = new Date(`${day}T12:00:00Z`);
  return new Intl.DateTimeFormat(lang === "he" ? "he-IL" : "en-GB", { day: "numeric", month: "numeric", timeZone: "UTC" }).format(date);
}

export function DayBars({
  days,
  measure,
  title,
}: {
  days: StatDay[];
  measure: "runs" | "tokens";
  title: string;
}) {
  const { t, lang } = useI18n();
  const [hover, setHover] = useState<number | null>(null);
  const value = (d: StatDay) => (measure === "runs" ? d.runs : d.tokens);
  const max = Math.max(1, ...days.map(value));
  const width = days.length * (BAR + GAP);
  const showFailed = measure === "runs" && days.some((d) => d.failed > 0);
  const every = Math.ceil(days.length / 7);
  const current = hover === null ? null : days[hover];
  return (
    <figure className="chart">
      <figcaption className="row">
        <span className="grow">{title}</span>
        {showFailed && (
          <span className="legend">
            <span className="key acc" aria-hidden="true" />
            {t("chOther")}
            <span className="key bad" aria-hidden="true" />
            {t("chFailed")}
          </span>
        )}
      </figcaption>
      <div className="plot" dir="ltr" onMouseLeave={() => setHover(null)}>
        <svg viewBox={`0 0 ${width} ${HEIGHT + 18}`} role="img" aria-label={title} preserveAspectRatio="none">
          <line className="base" x1="0" x2={width} y1={HEIGHT} y2={HEIGHT} />
          {days.map((d, i) => {
            const total = value(d);
            const h = total ? Math.max(2, (total / max) * (HEIGHT - 6)) : 0;
            const failedH = measure === "runs" && d.failed ? Math.max(2, (d.failed / max) * (HEIGHT - 6)) : 0;
            const x = i * (BAR + GAP) + GAP / 2;
            const restH = Math.max(0, h - failedH - (failedH && h > failedH ? 2 : 0));
            return (
              <g key={d.day} className={hover === i ? "on" : undefined}>
                {restH > 0 && <rect className="bar acc" x={x} y={HEIGHT - h} width={BAR} height={restH} rx="3" />}
                {failedH > 0 && <rect className="bar bad" x={x} y={HEIGHT - failedH} width={BAR} height={failedH} rx="3" />}
                {/* A wider target than the bar, so a pointer finds it. */}
                <rect
                  className="hit"
                  x={i * (BAR + GAP)}
                  y="0"
                  width={BAR + GAP}
                  height={HEIGHT}
                  onMouseEnter={() => setHover(i)}
                />
                {i % every === 0 && (
                  <text x={x + BAR / 2} y={HEIGHT + 14} textAnchor="middle">
                    {shortDay(d.day, lang)}
                  </text>
                )}
              </g>
            );
          })}
        </svg>
        {current && hover !== null && (
          <div
            className="tip"
            role="status"
            style={{ left: `${((hover + 0.5) / days.length) * 100}%` }}
          >
            <b>{shortDay(current.day, lang)}</b>
            <span>
              {title}: <span className="num">{formatNumber(value(current), lang)}</span>
            </span>
            {measure === "runs" && current.failed > 0 && (
              <span>
                {t("chFailed")}: <span className="num">{current.failed}</span>
              </span>
            )}
            {measure === "tokens" && current.cost_usd > 0 && (
              <span>
                {t("stCost")}: <span className="num">{formatMoney(current.cost_usd, lang)}</span>
              </span>
            )}
          </div>
        )}
      </div>
      <details className="tableview">
        <summary>{t("chTable")}</summary>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>{t("chDay")}</th>
                <th>{title}</th>
                {measure === "runs" ? <th>{t("chFailed")}</th> : <th>{t("stCost")}</th>}
              </tr>
            </thead>
            <tbody>
              {days.map((d) => (
                <tr key={d.day}>
                  <td className="num">{d.day}</td>
                  <td className="num">{formatNumber(value(d), lang)}</td>
                  <td className="num">{measure === "runs" ? d.failed : formatMoney(d.cost_usd, lang)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}
