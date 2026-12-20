// What the system pages share: the gate for system admins, the status
// badge of a service, and links to each tool's own console.
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { S, useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { useSession } from "../lib/session";
import { Icon } from "../shell/icons";
import type { IconName } from "../shell/icons";
import type { Consoles, HealthStatus } from "./types";

/** The system pages: a system admin, else a plain note (the API refuses
 * anyway; this says why). */
export function SystemOnly({ children }: { children: ReactNode }) {
  const { t } = useI18n();
  const session = useSession();
  if (session.loading) return null;
  if (!session.me?.system_admin) {
    return (
      <div className="wrap">
        <div className="note" role="status">
          <span className="grow">{t("adminModeOnly")}</span>
        </div>
      </div>
    );
  }
  return <>{children}</>;
}

const HEALTH_CLASS: Record<HealthStatus, string> = {
  ok: "ok",
  degraded: "part",
  unavailable: "need",
  not_configured: "mut",
};

export function HealthBadge({ status }: { status: HealthStatus }) {
  const { t } = useI18n();
  const known = status in HEALTH_CLASS;
  return (
    <span className={`badge ${known ? HEALTH_CLASS[status] : "mut"}`}>
      <span className="dot" aria-hidden="true" />
      {known ? t(`hs_${status}` as Key) : status}
    </span>
  );
}

/** A label for a known part, else its own name. */
export function serviceName(name: string, t: (key: Key) => string): string {
  const key = `svc_${name}`;
  return key in S ? t(key as Key) : name;
}

export function consoleFor(name: string, consoles: Consoles | undefined): { url: string; tool: string } | null {
  if (!consoles) return null;
  if (name === "zitadel" && consoles.zitadel) return { url: consoles.zitadel, tool: "Zitadel" };
  if (name === "grafana" && consoles.grafana) return { url: consoles.grafana, tool: "Grafana" };
  if (name === "temporal" && consoles.temporal_ui) return { url: consoles.temporal_ui, tool: "Temporal" };
  return null;
}

// One copy button for the whole interface.
export { CopyButton } from "../pages/CopyButton";

/** The head of every system page: an icon tile in the admin blue, the
 * title and what the page is for, facts about the installation on one
 * line, and the page's own actions. */
export function SysHead({
  icon,
  title,
  sub,
  meta,
  children,
}: {
  icon: IconName;
  title: ReactNode;
  sub?: ReactNode;
  meta?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <header className="syshead">
      <span className="sysicon" aria-hidden="true">
        <Icon name={icon} />
      </span>
      <div className="grow">
        <h1>{title}</h1>
        {sub && <p className="muted">{sub}</p>}
        {meta && <div className="sysmeta">{meta}</div>}
      </div>
      {children && <div className="row sysact">{children}</div>}
    </header>
  );
}

/** A small fact chip for the head (version, namespace, domain). */
export function Chip({ label, value, mono }: { label: ReactNode; value: ReactNode; mono?: boolean }) {
  return (
    <span className="chip">
      <span className="muted">{label}</span>
      <b className={mono ? "ltr" : undefined}>{value}</b>
    </span>
  );
}

/** A thin line of the last values, for a figure's trend. Decoration only:
 * the figure itself and the chart below carry the numbers. */
export function Sparkline({ values }: { values: number[] }) {
  if (values.length < 2) return null;
  const max = Math.max(...values, 1);
  const step = 100 / (values.length - 1);
  const points = values.map((v, i) => `${(i * step).toFixed(2)},${(28 - (v / max) * 26).toFixed(2)}`).join(" ");
  return (
    <svg className="spark" viewBox="0 0 100 30" preserveAspectRatio="none" aria-hidden="true" focusable="false">
      <polyline points={`0,30 ${points} 100,30`} className="spark-area" />
      <polyline points={points} className="spark-line" />
    </svg>
  );
}

export type Tone = "ok" | "warn" | "bad" | "info" | "plain";

/** One key figure: an icon, the number, what it counts and a trend. */
export function Kpi({
  icon,
  value,
  label,
  hint,
  tone = "plain",
  spark,
  to,
}: {
  icon: IconName;
  value: ReactNode;
  label: ReactNode;
  hint?: ReactNode;
  tone?: Tone;
  spark?: number[];
  to?: string;
}) {
  const body = (
    <>
      <span className={`kpi-ic ${tone}`} aria-hidden="true">
        <Icon name={icon} />
      </span>
      <b className="num kpi-v">{value}</b>
      <span className="kpi-l">{label}</span>
      {hint && <small className="muted">{hint}</small>}
      {spark && <Sparkline values={spark} />}
    </>
  );
  return to ? (
    <Link className="kpi card" to={to}>
      {body}
    </Link>
  ) : (
    <div className="kpi">{body}</div>
  );
}

/** Nothing to show yet, said plainly, with what to do about it. */
export function EmptyState({ icon, title, hint, children }: { icon: IconName; title: ReactNode; hint?: ReactNode; children?: ReactNode }) {
  return (
    <div className="emptystate">
      <span className="sysicon soft" aria-hidden="true">
        <Icon name={icon} />
      </span>
      <strong>{title}</strong>
      {hint && <p className="muted">{hint}</p>}
      {children}
    </div>
  );
}

/** Tabs for a page with parts (Temporal: overview, workflows, schedules). */
export function Tabs<T extends string>({
  tabs,
  value,
  onChange,
  label,
}: {
  tabs: { id: T; label: ReactNode; count?: number | null }[];
  value: T;
  onChange: (id: T) => void;
  label: string;
}) {
  return (
    <div className="systabs" role="tablist" aria-label={label}>
      {tabs.map((tab) => (
        <button key={tab.id} role="tab" type="button" aria-selected={value === tab.id} onClick={() => onChange(tab.id)}>
          {tab.label}
          {tab.count !== undefined && tab.count !== null && <span className="cnt num">{tab.count}</span>}
        </button>
      ))}
    </div>
  );
}
