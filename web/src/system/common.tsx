// What the system pages share: the gate for system admins, the status
// badge of a service, and links to each tool's own console.
import type { ReactNode } from "react";
import { useState } from "react";
import { S, useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import { useSession } from "../lib/session";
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

export function CopyButton({ text }: { text: string }) {
  const { t } = useI18n();
  const [done, setDone] = useState(false);
  return (
    <button
      className="btn sm"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setDone(true);
          setTimeout(() => setDone(false), 1500);
        } catch {
          /* no clipboard (an insecure page): the text is on screen to copy */
        }
      }}
    >
      {done ? t("copied") : t("copy")}
    </button>
  );
}
