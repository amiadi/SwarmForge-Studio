import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { ApiError } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import type { RunStatus } from "../lib/types";

export function PageHead({
  title,
  sub,
  crumb,
  children,
}: {
  title: ReactNode;
  sub?: ReactNode;
  crumb?: { to: string; label: string };
  children?: ReactNode;
}) {
  return (
    <>
      {crumb && (
        <div className="crumb">
          <Link to={crumb.to}>{crumb.label}</Link>
        </div>
      )}
      <div className="head">
        <div>
          <h1>{title}</h1>
          {sub && <p>{sub}</p>}
        </div>
        {children && <div className="row">{children}</div>}
      </div>
    </>
  );
}

export function Loading() {
  const { t } = useI18n();
  return (
    <p className="muted" role="status">
      {t("loading")}
    </p>
  );
}

export function errorText(error: unknown, t: (key: Key) => string): string {
  if (error instanceof ApiError) {
    if (error.status === 403) return t("noAccess");
    return error.detail || t("error");
  }
  return error instanceof Error ? error.message : t("error");
}

export function ErrorNote({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const { t } = useI18n();
  if (!error) return null;
  return (
    <div className="note bad" role="alert">
      <span className="grow">{errorText(error, t)}</span>
      {onRetry && (
        <button className="btn sm" onClick={onRetry}>
          {t("retry")}
        </button>
      )}
    </div>
  );
}

const STATUS_CLASS: Record<RunStatus, string> = {
  pending: "part",
  running: "ok live",
  succeeded: "ok",
  failed: "need",
  cancelled: "mut",
};

export function StatusBadge({ status }: { status: RunStatus }) {
  const { t } = useI18n();
  // A status this version doesn't know shows as it is, not as a crash.
  if (!(status in STATUS_CLASS)) return <span className="badge mut">{status}</span>;
  return <span className={`badge ${STATUS_CLASS[status]}`}>{t(`st_${status}` as Key)}</span>;
}

export function isActive(status: RunStatus): boolean {
  return status === "pending" || status === "running";
}
