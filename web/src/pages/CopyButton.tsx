import { useState } from "react";
import { useI18n } from "../lib/i18n";

/** Copies a value the page shows once (an invite link, a webhook
 * address). Where the browser refuses, the value stays on screen to
 * select by hand. */
export function CopyButton({ text }: { text: string }) {
  const { t } = useI18n();
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      className="btn sm"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setDone(true);
        } catch {
          setDone(false);
        }
      }}
    >
      {done ? t("copied") : t("copy")}
    </button>
  );
}
