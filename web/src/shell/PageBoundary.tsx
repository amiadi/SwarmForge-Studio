// Catches a page that fails while drawing, so one bad page shows a note
// with the error instead of blanking the whole interface. Layout keys it
// by path, so moving to another page starts it fresh.
import { Component } from "react";
import type { ErrorInfo, ReactNode } from "react";
import { useI18n } from "../lib/i18n";

function Failed({ error }: { error: Error }) {
  const { t } = useI18n();
  return (
    <div className="wrap">
      <div className="panel" role="alert">
        <h1>{t("pageFailed")}</h1>
        <p>{t("pageFailedHint")}</p>
        <pre className="out ltr" dir="ltr">{error.message}</pre>
        <button className="btn pri" onClick={() => window.location.reload()}>
          {t("reloadPage")}
        </button>
      </div>
    </div>
  );
}

export class PageBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state: { error: Error | null } = { error: null };

  static getDerivedStateFromError(error: unknown) {
    return { error: error instanceof Error ? error : new Error(String(error)) };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("page failed", error, info.componentStack);
  }

  render() {
    return this.state.error ? <Failed error={this.state.error} /> : this.props.children;
  }
}
