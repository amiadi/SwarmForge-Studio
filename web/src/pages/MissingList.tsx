// "What's missing" before a run (GET /v1/swarms/{id}/readiness,
// app/api/readiness.py): every reason the run button is off, each with
// where it's fixed, or whom to ask when the person can't fix it.
import { Link } from "react-router-dom";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import type { ReadinessMissing } from "../lib/types";

const TEXT: Record<ReadinessMissing["code"], Key> = {
  no_access: "missNoAccess",
  no_agents: "missNoAgents",
  no_model_key: "missNoModelKey",
  no_default_key: "missNoDefaultKey",
  key_not_found: "missKeyNotFound",
  tool_refused: "missToolRefused",
};

const ASK: Record<ReadinessMissing["code"], Key> = {
  no_access: "missAskSponsor",
  no_agents: "missAskEditor",
  no_model_key: "missAskEditor",
  no_default_key: "missAskEditor",
  key_not_found: "missAskEditor",
  tool_refused: "missAskAdmin",
};

export function MissingList({ missing }: { missing: ReadinessMissing[] }) {
  const { t } = useI18n();
  return (
    <div className="note missing" id="run-missing" role="status">
      <strong>{t("missTitle")}</strong>
      <ul>
        {missing.map((m, i) => (
          <li key={`${m.code}-${i}`}>
            <span>{t(TEXT[m.code], { detail: m.detail ?? "" })}</span>{" "}
            {m.can_fix ? (
              <Link className="lk" to={m.fix}>
                {t("missFix")}
              </Link>
            ) : (
              <span className="muted">{t(ASK[m.code])}</span>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
