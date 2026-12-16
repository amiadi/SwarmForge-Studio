// The org's tool policy (app/api/routers/security.py,
// app/security/tool_policy.py): which tools its agents may use, which
// declared capabilities are refused, lower limits, and which hosts
// network tools may reach. Saving replaces the whole policy; it
// applies to runs that start afterwards.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { Key } from "../lib/i18n";
import type { Tool, ToolPolicy as Policy } from "../lib/types";
import { ErrorNote, Loading, PageHead } from "./common";

export const PERMISSIONS = [
  "network",
  "external_write",
  "filesystem_read",
  "filesystem_write",
  "subprocess",
  "credentials",
] as const;

interface Form {
  limitTools: boolean;
  allowedTools: string;
  deniedTools: string;
  deniedPermissions: string[];
  maxTimeout: string;
  maxOutput: string;
  limitHosts: boolean;
  allowedHosts: string;
}

export function lines(text: string): string[] {
  return text
    .split(/[\n,]/)
    .map((s) => s.trim())
    .filter(Boolean);
}

export function toForm(p: Policy | undefined): Form {
  return {
    limitTools: p?.allowed_tools != null,
    allowedTools: (p?.allowed_tools ?? []).join("\n"),
    deniedTools: (p?.denied_tools ?? []).join("\n"),
    deniedPermissions: p?.denied_permissions ?? [],
    maxTimeout: p?.max_timeout_seconds != null ? String(p.max_timeout_seconds) : "",
    maxOutput: p?.max_output_chars != null ? String(p.max_output_chars) : "",
    limitHosts: p?.allowed_hosts != null,
    allowedHosts: (p?.allowed_hosts ?? []).join("\n"),
  };
}

export function toBody(f: Form) {
  return {
    allowed_tools: f.limitTools ? lines(f.allowedTools) : null,
    denied_tools: lines(f.deniedTools),
    denied_permissions: f.deniedPermissions,
    max_timeout_seconds: f.maxTimeout.trim() ? Number(f.maxTimeout) : null,
    max_output_chars: f.maxOutput.trim() ? Number(f.maxOutput) : null,
    allowed_hosts: f.limitHosts ? lines(f.allowedHosts) : null,
  };
}

export function ToolPolicy() {
  const { t, relative } = useI18n();
  const client = useQueryClient();
  const policy = useQuery({ queryKey: ["tool-policy"], queryFn: () => api<Policy>("/v1/security/tool-policy") });
  const tools = useQuery({ queryKey: ["tools"], queryFn: () => api<Tool[]>("/v1/tools") });
  const [form, setForm] = useState<Form>(toForm(undefined));
  useEffect(() => {
    if (policy.data) setForm(toForm(policy.data));
  }, [policy.data]);
  const set = (patch: Partial<Form>) => setForm((f) => ({ ...f, ...patch }));
  const save = useMutation({
    mutationFn: () => api<Policy>("/v1/security/tool-policy", { method: "PUT", body: toBody(form) }),
    onSuccess: (saved) => {
      client.setQueryData(["tool-policy"], saved);
      client.invalidateQueries({ queryKey: ["tools"] });
    },
  });
  const reset = useMutation({
    mutationFn: () => api<void>("/v1/security/tool-policy", { method: "DELETE" }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ["tool-policy"] });
      client.invalidateQueries({ queryKey: ["tools"] });
    },
  });
  const installed = (tools.data ?? []).map((x) => x.name);
  const hasPolicy = Boolean(policy.data?.updated_at);

  if (policy.isLoading) {
    return (
      <div className="wrap">
        <PageHead title={t("policyTitle")} sub={t("policySub")} />
        <Loading />
      </div>
    );
  }
  return (
    <div className="wrap">
      <PageHead title={t("policyTitle")} sub={t("policySub")}>
        {hasPolicy && (
          <button
            className="btn danger"
            disabled={reset.isPending}
            onClick={() => window.confirm(t("policyResetConfirm")) && reset.mutate()}
          >
            {t("policyReset")}
          </button>
        )}
      </PageHead>
      <ErrorNote error={policy.error ?? reset.error} onRetry={policy.error ? () => policy.refetch() : undefined} />
      <p className="muted">
        {hasPolicy ? t("policyChanged", { when: relative(policy.data?.updated_at) }) : t("policyNone")}{" "}
        {t("policyNextRuns")}
      </p>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <section className="panel">
          <h2>{t("whichTools")}</h2>
          <div className="row">
            <label className="chip">
              <input type="radio" name="tools-mode" checked={!form.limitTools} onChange={() => set({ limitTools: false })} />
              {t("anyTool")}
            </label>
            <label className="chip">
              <input type="radio" name="tools-mode" checked={form.limitTools} onChange={() => set({ limitTools: true })} />
              {t("onlyTheseTools")}
            </label>
          </div>
          {form.limitTools && (
            <div className="field">
              <label className="l" htmlFor="p-allowed">{t("toolPatterns")}</label>
              <textarea id="p-allowed" className="in pat" value={form.allowedTools} onChange={(e) => set({ allowedTools: e.target.value })} />
            </div>
          )}
          <div className="field">
            <label className="l" htmlFor="p-denied">{t("deniedTools")}</label>
            <textarea id="p-denied" className="in pat" value={form.deniedTools} onChange={(e) => set({ deniedTools: e.target.value })} />
          </div>
          {installed.length > 0 && (
            <p className="muted">
              {t("toolsHere")}{" "}
              <span className="ltr">{installed.join(", ")}</span>
            </p>
          )}
        </section>
        <section className="panel">
          <h2>{t("deniedPerms")}</h2>
          <p className="muted">{t("deniedPermsHint")}</p>
          <div className="chips">
            {PERMISSIONS.map((perm) => (
              <label className="chip" key={perm}>
                <input
                  type="checkbox"
                  checked={form.deniedPermissions.includes(perm)}
                  onChange={(e) =>
                    set({
                      deniedPermissions: e.target.checked
                        ? [...form.deniedPermissions, perm]
                        : form.deniedPermissions.filter((p) => p !== perm),
                    })
                  }
                />
                {t(`perm_${perm}` as Key)}
              </label>
            ))}
          </div>
        </section>
        <section className="panel">
          <h2>{t("limits")}</h2>
          <div className="f2">
            <div className="field">
              <label className="l" htmlFor="p-timeout">{t("maxTimeout")}</label>
              <input id="p-timeout" className="in ltr" dir="ltr" type="number" min={1} max={3600} step="any" value={form.maxTimeout} onChange={(e) => set({ maxTimeout: e.target.value })} />
            </div>
            <div className="field">
              <label className="l" htmlFor="p-output">{t("maxOutput")}</label>
              <input id="p-output" className="in ltr" dir="ltr" type="number" min={100} max={1000000} step={1} value={form.maxOutput} onChange={(e) => set({ maxOutput: e.target.value })} />
            </div>
          </div>
          <p className="muted">{t("limitsHint")}</p>
        </section>
        <section className="panel">
          <h2>{t("hosts")}</h2>
          <div className="row">
            <label className="chip">
              <input type="radio" name="hosts-mode" checked={!form.limitHosts} onChange={() => set({ limitHosts: false })} />
              {t("anyHost")}
            </label>
            <label className="chip">
              <input type="radio" name="hosts-mode" checked={form.limitHosts} onChange={() => set({ limitHosts: true })} />
              {t("onlyTheseHosts")}
            </label>
          </div>
          {form.limitHosts && (
            <div className="field">
              <label className="l" htmlFor="p-hosts">{t("hostPatterns")}</label>
              <textarea id="p-hosts" className="in pat" value={form.allowedHosts} onChange={(e) => set({ allowedHosts: e.target.value })} />
            </div>
          )}
        </section>
        <ErrorNote error={save.error} />
        {save.isSuccess && !save.isPending && (
          <div className="note good" role="status">
            <span className="grow">{t("saved")}</span>
          </div>
        )}
        <div className="row">
          <span className="grow" />
          <button type="submit" className="btn pri" disabled={save.isPending}>{t("save")}</button>
        </div>
      </form>
    </div>
  );
}
