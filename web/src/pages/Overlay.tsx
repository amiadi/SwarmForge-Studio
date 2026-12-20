// A panel over the page for a short guided task (connecting a sign-in
// provider, and anything else that needs steps beside a form). Escape or
// the close button closes it; a click outside doesn't, so a half-filled
// form isn't lost. Focus moves into it and back to where it was.
import { useEffect, useId, useRef } from "react";
import type { ReactNode } from "react";
import { useI18n } from "../lib/i18n";
import { CopyButton } from "./CopyButton";

export function Overlay({
  title,
  sub,
  onClose,
  children,
}: {
  title: ReactNode;
  sub?: ReactNode;
  onClose: () => void;
  children: ReactNode;
}) {
  const { t } = useI18n();
  const id = useId();
  const box = useRef<HTMLDivElement>(null);
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    const before = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    box.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close.current();
    };
    document.addEventListener("keydown", onKey);
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = overflow;
      before?.focus();
    };
  }, []);
  return (
    <div className="ovl">
      <div className="dlg" role="dialog" aria-modal="true" aria-labelledby={id} tabIndex={-1} ref={box}>
        <div className="dlg-h">
          <div className="grow">
            <h2 id={id}>{title}</h2>
            {sub && <p className="muted">{sub}</p>}
          </div>
          <button type="button" className="btn sm" onClick={onClose} aria-label={t("close")}>
            ✕
          </button>
        </div>
        <div className="dlg-b">{children}</div>
      </div>
    </div>
  );
}

/** Text with **bold** parts (what to click or pick). */
export function Strong({ text }: { text: string }) {
  const parts = text.split(/\*\*(.+?)\*\*/g);
  return <>{parts.map((part, i) => (i % 2 ? <strong key={i}>{part}</strong> : part))}</>;
}

/** One value to copy: on a line, or as a block (a script). */
export function CopyValue({ value, block }: { value: string; block?: boolean }) {
  if (block) {
    return (
      <div className="copyblock">
        <pre className="ltr" dir="ltr">
          <code>{value}</code>
        </pre>
        <CopyButton text={value} />
      </div>
    );
  }
  return (
    <div className="copyline">
      <code className="ltr grow" dir="ltr">
        {value}
      </code>
      <CopyButton text={value} />
    </div>
  );
}
