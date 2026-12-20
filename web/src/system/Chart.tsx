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

/** A line over time for one measure (a Grafana chart's points), with a
 * crosshair and tooltip at the nearest point and the same numbers as a
 * table. */
export function TimeLine({ points, title, unitTime }: { points: [number, number][]; title: string; unitTime: "short" | "long" }) {
  const { t, lang } = useI18n();
  const [hover, setHover] = useState<number | null>(null);
  const W = 480;
  const H = 110;
  if (!points.length) {
    return (
      <figure className="chart">
        <figcaption>{title}</figcaption>
        <p className="muted">{t("serNoData")}</p>
      </figure>
    );
  }
  const t0 = points[0][0];
  const t1 = points[points.length - 1][0];
  const span = Math.max(1, t1 - t0);
  const max = Math.max(...points.map((p) => p[1]), 0) || 1;
  const x = (time: number) => ((time - t0) / span) * W;
  const y = (value: number) => H - (value / max) * (H - 8);
  const path = points.map((p, i) => `${i ? "L" : "M"}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(" ");
  const area = `${path} L${x(t1).toFixed(1)},${H} L0,${H} Z`;
  const fmt = new Intl.DateTimeFormat(lang === "he" ? "he-IL" : "en-GB", unitTime === "short" ? { timeStyle: "short" } : { dateStyle: "short", timeStyle: "short" });
  const when = (time: number) => fmt.format(new Date(time * 1000));
  const current = hover === null ? null : points[hover];
  const value = (v: number) => new Intl.NumberFormat(lang === "he" ? "he-IL" : "en-GB", { maximumFractionDigits: 2 }).format(v);
  return (
    <figure className="chart">
      <figcaption className="row">
        <span className="grow">{title}</span>
        <span className="muted num">{value(points[points.length - 1][1])}</span>
      </figcaption>
      <div
        className="plot"
        dir="ltr"
        onMouseLeave={() => setHover(null)}
        onMouseMove={(e) => {
          const box = e.currentTarget.getBoundingClientRect();
          const at = t0 + ((e.clientX - box.left) / Math.max(1, box.width)) * span;
          let best = 0;
          points.forEach((p, i) => {
            if (Math.abs(p[0] - at) < Math.abs(points[best][0] - at)) best = i;
          });
          setHover(best);
        }}
      >
        <svg viewBox={`0 0 ${W} ${H + 16}`} role="img" aria-label={title} preserveAspectRatio="none">
          <line className="base" x1="0" x2={W} y1={H} y2={H} />
          <path className="area" d={area} />
          <path className="line" d={path} />
          {current && <line className="cross" x1={x(current[0])} x2={x(current[0])} y1="0" y2={H} />}
          {current && <circle className="pt" cx={x(current[0])} cy={y(current[1])} r="4" />}
          <text x="0" y={H + 13}>{when(t0)}</text>
          <text x={W} y={H + 13} textAnchor="end">
            {when(t1)}
          </text>
        </svg>
        {current && (
          <div className="tip" role="status" style={{ left: `${(x(current[0]) / W) * 100}%` }}>
            <b>{when(current[0])}</b>
            <span className="num">{value(current[1])}</span>
          </div>
        )}
      </div>
      <details className="tableview">
        <summary>{t("chTable")}</summary>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>{t("serTime")}</th>
                <th>{t("serValue")}</th>
              </tr>
            </thead>
            <tbody>
              {points.map((p) => (
                <tr key={p[0]}>
                  <td>{when(p[0])}</td>
                  <td className="num">{value(p[1])}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}
