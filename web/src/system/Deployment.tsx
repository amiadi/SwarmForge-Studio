// /app/system/deployment: what each part of the installation runs next to
// what this release installs, and the addresses it answers on, with a way
// to add one. Replaces the old /admin/deployment page.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { ErrorNote, Loading } from "../pages/common";
import { CopyButton, SysHead, serviceName } from "./common";
import type { ComponentVersion, SystemDeployment, SystemVersions } from "./types";

function VersionBadge({ version }: { version: ComponentVersion }) {
  const { t } = useI18n();
  if (version.matches === true) return <span className="badge ok">{t("verSame")}</span>;
  if (version.matches === false) return <span className="badge part">{t("verDiffers")}</span>;
  return <span className="badge mut">{t("verUnknown")}</span>;
}

function Versions() {
  const { t } = useI18n();
  const versions = useQuery({ queryKey: ["admin-versions"], queryFn: () => api<SystemVersions>("/v1/admin/versions") });
  const differs = versions.data?.components.some((c) => c.matches === false);
  return (
    <section className="panel" aria-labelledby="ver-title">
      <h2 id="ver-title">{t("verTitle")}</h2>
      <ErrorNote error={versions.error} onRetry={() => versions.refetch()} />
      {versions.isLoading && <Loading />}
      {versions.data && (
        <>
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>{t("verPart")}</th>
                  <th>{t("verInstalled")}</th>
                  <th>{t("verPinned")}</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {versions.data.components.map((c) => (
                  <tr key={c.name}>
                    <td>
                      {serviceName(c.name, t)}
                      {c.detail && <small className="muted block">{c.detail}</small>}
                    </td>
                    <td className="ltr">{c.installed ?? "–"}</td>
                    <td className="ltr">{c.pinned ?? "–"}</td>
                    <td>{c.name !== "swarmforge" && <VersionBadge version={c} />}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {versions.data.build && (
            <p className="muted">
              {t("verBuild")}: <span className="ltr">{versions.data.build}</span>
            </p>
          )}
          {differs && <p className="hint">{t("verDiffersHint")}</p>}
        </>
      )}
    </section>
  );
}

function AddAddress({ deployment }: { deployment: SystemDeployment }) {
  const { t } = useI18n();
  const client = useQueryClient();
  const [domain, setDomain] = useState("");
  const add = useMutation({
    mutationFn: (value: string) => api<{ domain: string }>("/v1/deployment/domains", { body: { domain: value } }),
    onSuccess: () => {
      setDomain("");
      void client.invalidateQueries({ queryKey: ["admin-deployment"] });
    },
  });
  if (!deployment.can_add_domain_live) {
    return (
      <div className="field">
        <h3>{t("addrAdd")}</h3>
        <p className="muted">{t("addrAddManual")}</p>
        <div className="row">
          <code className="secret ltr grow">{deployment.add_domain_command}</code>
          <CopyButton text={deployment.add_domain_command} />
        </div>
      </div>
    );
  }
  return (
    <form
      className="field"
      onSubmit={(e) => {
        e.preventDefault();
        if (domain.trim()) add.mutate(domain.trim());
      }}
    >
      <h3>
        <label htmlFor="new-domain">{t("addrAdd")}</label>
      </h3>
      <p className="hint">{t("addrAddHint")}</p>
      <div className="row">
        <input
          id="new-domain"
          className="in grow ltr"
          dir="ltr"
          value={domain}
          placeholder={t("addrPlaceholder")}
          onChange={(e) => setDomain(e.target.value)}
        />
        <button className="btn pri" disabled={!domain.trim() || add.isPending}>
          {t("addrAdd")}
        </button>
      </div>
      <ErrorNote error={add.error} />
      {add.data && (
        <div className="note good" role="status">
          <span className="grow">{t("addrAdded", { domain: add.data.domain })}</span>
        </div>
      )}
    </form>
  );
}

function Addresses() {
  const { t } = useI18n();
  const deployment = useQuery({
    queryKey: ["admin-deployment"],
    queryFn: () => api<SystemDeployment>("/v1/admin/deployment"),
  });
  const d = deployment.data;
  return (
    <section className="panel" aria-labelledby="addr-title">
      <h2 id="addr-title">{t("addrTitle")}</h2>
      <ErrorNote error={deployment.error} onRetry={() => deployment.refetch()} />
      {deployment.isLoading && <Loading />}
      {d && (
        <>
          <h3>{t("addrSignIn")}</h3>
          <ul className="list addrs">
            {d.trusted_issuers.map((issuer) => (
              <li key={issuer} className="item">
                <span className="t ltr">{issuer}</span>
                <CopyButton text={issuer} />
              </li>
            ))}
          </ul>
          {d.zitadel_domains && (
            <>
              <h3>{t("addrZitadel")}</h3>
              <ul className="list addrs">
                {d.zitadel_domains.map((domain) => (
                  <li key={domain.domain} className="item">
                    <span className="t ltr">{domain.domain}</span>
                    {domain.primary && <span className="badge ok">{t("addrPrimary")}</span>}
                    {domain.generated && <span className="badge mut">{t("addrGenerated")}</span>}
                  </li>
                ))}
              </ul>
            </>
          )}
          <AddAddress deployment={d} />
          <p className="muted small">
            <a className="lk" href="/admin/deployment?classic=1">
              {t("addrClassic")}
            </a>
          </p>
        </>
      )}
    </section>
  );
}

export function SystemDeploymentPage() {
  const { t } = useI18n();
  return (
    <div className="wrap system">
      <SysHead icon="server" title={t("depTitle")} sub={t("depSub")} />
      <Versions />
      <Addresses />
    </div>
  );
}
