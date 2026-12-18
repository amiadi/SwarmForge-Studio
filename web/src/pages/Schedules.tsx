// A swarm's schedules: when it runs by itself, with which task and key.
// Shown on the swarm's page once it's saved. Times are entered in the
// schedule's own time zone (the browser's by default); the next run is
// shown in the browser's.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { atLeast } from "../lib/access";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import type { Key, Lang } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { ModelKey, Run, Schedule, ScheduleKind, ScheduleSpec, SwarmLevel } from "../lib/types";
import { ErrorNote, StatusBadge } from "./common";

const KINDS: ScheduleKind[] = ["once", "daily", "weekly", "monthly", "cron"];
const CRON_EXAMPLE = "*/30 8-18 * * 0-4";

export function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Jerusalem";
  } catch {
    return "Asia/Jerusalem";
  }
}

function timeZones(): string[] {
  const intl = Intl as unknown as { supportedValuesOf?: (key: string) => string[] };
  try {
    return intl.supportedValuesOf?.("timeZone") ?? [];
  } catch {
    return [];
  }
}

/** Short weekday names, Sunday first (2023-01-01 was a Sunday). */
export function weekdayNames(lang: Lang): string[] {
  const fmt = new Intl.DateTimeFormat(lang === "he" ? "he-IL" : "en-GB", { weekday: "short", timeZone: "UTC" });
  return Array.from({ length: 7 }, (_, i) => fmt.format(new Date(Date.UTC(2023, 0, 1 + i))));
}

/** The schedule in words, e.g. "On Sun, Thu at 08:30". */
export function describeSpec(
  spec: ScheduleSpec,
  t: (key: "everyDayAt" | "weeklyAt" | "monthlyAt" | "onceAt" | "cronAt", vars: Record<string, string | number>) => string,
  lang: Lang,
): string {
  const time = spec.time ?? "";
  switch (spec.kind) {
    case "daily":
      return t("everyDayAt", { time });
    case "weekly": {
      const names = weekdayNames(lang);
      return t("weeklyAt", { days: (spec.days ?? []).map((d) => names[d]).join(", "), time });
    }
    case "monthly":
      return t("monthlyAt", { day: spec.day ?? "", time });
    case "once":
      return t("onceAt", { date: spec.date ?? "", time });
    default:
      return t("cronAt", { cron: spec.cron ?? "" });
  }
}

interface Draft {
  name: string;
  task: string;
  credential_id: string;
  kind: ScheduleKind;
  time: string;
  date: string;
  days: number[];
  day: number;
  cron: string;
  timezone: string;
}

function blankDraft(): Draft {
  const tomorrow = new Date(Date.now() + 86_400_000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return {
    name: "",
    task: "",
    credential_id: "",
    kind: "daily",
    time: "08:00",
    date: `${tomorrow.getFullYear()}-${pad(tomorrow.getMonth() + 1)}-${pad(tomorrow.getDate())}`,
    days: [0],
    day: 1,
    cron: CRON_EXAMPLE,
    timezone: browserTimeZone(),
  };
}

function draftOf(schedule: Schedule): Draft {
  const blank = blankDraft();
  const { spec } = schedule;
  return {
    name: schedule.name,
    task: schedule.task,
    credential_id: schedule.credential_id ?? "",
    kind: spec.kind,
    time: spec.time ?? blank.time,
    date: spec.date ?? blank.date,
    days: spec.days ?? blank.days,
    day: spec.day ?? blank.day,
    cron: spec.cron ?? blank.cron,
    timezone: schedule.timezone,
  };
}

function specOf(draft: Draft): ScheduleSpec {
  switch (draft.kind) {
    case "once":
      return { kind: "once", date: draft.date, time: draft.time };
    case "weekly":
      return { kind: "weekly", days: [...draft.days].sort(), time: draft.time };
    case "monthly":
      return { kind: "monthly", day: draft.day, time: draft.time };
    case "cron":
      return { kind: "cron", cron: draft.cron.trim() };
    default:
      return { kind: "daily", time: draft.time };
  }
}

function ScheduleForm({
  swarmId,
  editing,
  keys,
  onDone,
}: {
  swarmId: string;
  editing: Schedule | null;
  keys: ModelKey[];
  onDone: () => void;
}) {
  const { t, lang } = useI18n();
  const client = useQueryClient();
  const [draft, setDraft] = useState<Draft>(editing ? draftOf(editing) : blankDraft());
  const [daysError, setDaysError] = useState(false);
  const session = useSession();
  const someoneElses = Boolean(editing && editing.created_by && editing.created_by !== session.me?.user_id);
  const [runAsMe, setRunAsMe] = useState(false);
  const zones = timeZones();
  const names = weekdayNames(lang);
  const set = (patch: Partial<Draft>) => setDraft((d) => ({ ...d, ...patch }));

  const save = useMutation({
    mutationFn: () => {
      const body = {
        name: draft.name.trim(),
        task: draft.task,
        spec: specOf(draft),
        timezone: draft.timezone.trim(),
        credential_id: draft.credential_id || null,
        ...(runAsMe ? { run_as_me: true } : {}),
      };
      return editing
        ? api<Schedule>(`/v1/swarms/${swarmId}/schedules/${editing.id}`, { method: "PATCH", body })
        : api<Schedule>(`/v1/swarms/${swarmId}/schedules`, { body });
    },
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ["schedules", swarmId] });
      onDone();
    },
  });

  return (
    <form
      className="agent"
      aria-label={editing ? t("editSchedule") : t("newSchedule")}
      onSubmit={(e) => {
        e.preventDefault();
        if (draft.kind === "weekly" && draft.days.length === 0) {
          setDaysError(true);
          return;
        }
        setDaysError(false);
        save.mutate();
      }}
    >
      <h3>{editing ? t("editSchedule") : t("newSchedule")}</h3>
      <ErrorNote error={save.error} />
      <div className="f2">
        <div className="field">
          <label className="l" htmlFor="sc-name">{t("scheduleName")}</label>
          <input id="sc-name" className="in" dir="auto" required maxLength={200} value={draft.name} onChange={(e) => set({ name: e.target.value })} />
        </div>
        <div className="field">
          <label className="l" htmlFor="sc-key">{t("keyToUse")}</label>
          <select id="sc-key" className="in" value={draft.credential_id} onChange={(e) => set({ credential_id: e.target.value })}>
            <option value="">{t("defaultKey")}</option>
            {keys.map((k) => (
              <option key={k.id} value={k.id}>{k.name}</option>
            ))}
          </select>
        </div>
      </div>
      <div className="field">
        <label className="l" htmlFor="sc-task">{t("task")}</label>
        <textarea id="sc-task" className="in" dir="auto" required rows={4} placeholder={t("taskHint")} value={draft.task} onChange={(e) => set({ task: e.target.value })} />
      </div>
      <div className="f2">
        <div className="field">
          <label className="l" htmlFor="sc-kind">{t("repeats")}</label>
          <select id="sc-kind" className="in" value={draft.kind} onChange={(e) => set({ kind: e.target.value as ScheduleKind })}>
            {KINDS.map((kind) => (
              <option key={kind} value={kind}>{t(`kind_${kind}` as Key)}</option>
            ))}
          </select>
        </div>
        {draft.kind === "once" && (
          <div className="field">
            <label className="l" htmlFor="sc-date">{t("onDate")}</label>
            <input id="sc-date" className="in ltr" type="date" required value={draft.date} onChange={(e) => set({ date: e.target.value })} />
          </div>
        )}
        {draft.kind === "monthly" && (
          <div className="field">
            <label className="l" htmlFor="sc-day">{t("dayOfMonth")}</label>
            <input id="sc-day" className="in" type="number" min={1} max={31} required value={draft.day} onChange={(e) => set({ day: Number(e.target.value) })} />
            <div className="hint">{t("dayOfMonthHint")}</div>
          </div>
        )}
        {draft.kind !== "cron" && (
          <div className="field">
            <label className="l" htmlFor="sc-time">{t("atTime")}</label>
            <input id="sc-time" className="in ltr" type="time" required value={draft.time} onChange={(e) => set({ time: e.target.value })} />
          </div>
        )}
        <div className="field">
          <label className="l" htmlFor="sc-tz">{t("timeZone")}</label>
          <input id="sc-tz" className="in ltr" required list="sc-tz-list" value={draft.timezone} onChange={(e) => set({ timezone: e.target.value })} />
          <datalist id="sc-tz-list">
            {zones.map((zone) => (
              <option key={zone} value={zone} />
            ))}
          </datalist>
        </div>
      </div>
      {draft.kind === "weekly" && (
        <fieldset className="field plain">
          <legend className="l">{t("onDays")}</legend>
          <div className="chips">
            {names.map((label, day) => (
              <label key={day} className="chip">
                <input
                  type="checkbox"
                  checked={draft.days.includes(day)}
                  onChange={(e) => set({ days: e.target.checked ? [...draft.days, day] : draft.days.filter((d) => d !== day) })}
                />
                {label}
              </label>
            ))}
          </div>
          {daysError && <div className="note bad" role="alert">{t("pickDays")}</div>}
        </fieldset>
      )}
      {draft.kind === "cron" && (
        <div className="field">
          <label className="l" htmlFor="sc-cron">{t("cronExpr")}</label>
          <input id="sc-cron" className="in ltr" required value={draft.cron} onChange={(e) => set({ cron: e.target.value })} />
          <div className="hint">
            {t("cronHint")} <code dir="ltr">{CRON_EXAMPLE}</code>
          </div>
        </div>
      )}
      {someoneElses && (
        <label className="chip">
          <input type="checkbox" checked={runAsMe} onChange={(e) => setRunAsMe(e.target.checked)} />
          {t("runAsMe")}
        </label>
      )}
      <div className="row">
        <button className="btn pri" type="submit" disabled={save.isPending}>{t("save")}</button>
        <button type="button" className="btn" onClick={onDone}>{t("cancel")}</button>
      </div>
    </form>
  );
}

function ScheduleRow({
  swarmId,
  schedule,
  canRun,
  canEdit,
  onEdit,
}: {
  swarmId: string;
  schedule: Schedule;
  canRun: boolean;
  canEdit: boolean;
  onEdit: () => void;
}) {
  const { t, lang, dateTime } = useI18n();
  const client = useQueryClient();
  const navigate = useNavigate();
  const url = `/v1/swarms/${swarmId}/schedules/${schedule.id}`;
  const refresh = () => client.invalidateQueries({ queryKey: ["schedules", swarmId] });
  const toggle = useMutation({
    mutationFn: (body: Record<string, unknown>) => api<Schedule>(url, { method: "PATCH", body }),
    onSuccess: refresh,
  });
  const remove = useMutation({ mutationFn: () => api<void>(url, { method: "DELETE" }), onSuccess: refresh });
  const runNow = useMutation({
    mutationFn: () => api<Run>(`${url}/run`, { method: "POST" }),
    onSuccess: (run) => {
      client.invalidateQueries({ queryKey: ["runs"] });
      navigate(`/runs/${run.id}`);
    },
  });
  const busy = toggle.isPending || remove.isPending || runNow.isPending;
  const next = schedule.next_runs[0];
  return (
    <li className="agent" aria-label={schedule.name}>
      <div className="row">
        <strong className="grow">{schedule.name}</strong>
        {!schedule.enabled && <span className="badge mut">{t("paused")}</span>}
        {canRun && (
          <button className="btn sm" disabled={busy} onClick={() => runNow.mutate()}>{t("runNow")}</button>
        )}
        {canEdit && (
          <>
            <button className="btn sm" disabled={busy} onClick={() => toggle.mutate({ enabled: !schedule.enabled })}>
              {schedule.enabled ? t("pause") : t("resume")}
            </button>
            <button className="btn sm" disabled={busy} onClick={onEdit}>{t("edit")}</button>
            <button
              className="btn sm danger"
              disabled={busy}
              onClick={() => window.confirm(t("confirmDelete", { name: schedule.name })) && remove.mutate()}
            >
              {t("delete")}
            </button>
          </>
        )}
      </div>
      <p className="muted">
        {describeSpec(schedule.spec, t, lang)} <span className="ltr">({schedule.timezone})</span>
      </p>
      <dl className="kv">
        <dt>{t("nextRun")}</dt>
        <dd>
          {schedule.scheduler !== "ok"
            ? "—"
            : !schedule.enabled
              ? t("paused")
              : next
                ? dateTime(next)
                : t("noMoreRuns")}
        </dd>
        <dt>{t("lastRun")}</dt>
        <dd>
          {schedule.last_run_id ? (
            <span className="row">
              <Link className="lk" to={`/runs/${schedule.last_run_id}`}>{dateTime(schedule.last_fired_at)}</Link>
              {schedule.last_run_status && <StatusBadge status={schedule.last_run_status} />}
            </span>
          ) : (
            "—"
          )}
        </dd>
      </dl>
      {schedule.last_error && (
        <div className="note bad">{t("lastSkipped", { reason: schedule.last_error })}</div>
      )}
      {schedule.scheduler === "missing" && (
        <div className="note bad">
          <span className="grow">{t("schedMissing")}</span>
          {canEdit && (
            <button className="btn sm" disabled={busy} onClick={() => toggle.mutate({})}>{t("recreate")}</button>
          )}
        </div>
      )}
      {schedule.scheduler === "unreachable" && <div className="note">{t("schedUnreachable")}</div>}
      <ErrorNote error={toggle.error ?? remove.error ?? runNow.error} />
    </li>
  );
}

/** A swarm's schedules. With `run` on the swarm you manage your own;
 * with `edit`, anyone's (app/api/routers/schedules.py). */
export function SwarmSchedules({ swarmId, level }: { swarmId: string; level: SwarmLevel | null }) {
  const { t } = useI18n();
  const session = useSession();
  const canEdit = atLeast(level, "run");
  const mayManage = (s: Schedule) => atLeast(level, s.created_by === session.me?.user_id ? "run" : "edit");
  const list = useQuery({
    queryKey: ["schedules", swarmId],
    queryFn: () => api<Schedule[]>(`/v1/swarms/${swarmId}/schedules`),
  });
  const keys = useQuery({ queryKey: ["keys"], queryFn: () => api<ModelKey[]>("/v1/model-credentials"), enabled: canEdit });
  // null: no form; "new"; or the id of the schedule being edited.
  const [form, setForm] = useState<string | null>(null);
  const schedules = list.data ?? [];
  const editing = schedules.find((s) => s.id === form) ?? null;
  return (
    <section className="panel" aria-labelledby="schedules-title">
      <div className="row">
        <h2 id="schedules-title" className="grow">{t("schedules")}</h2>
        {canEdit && form === null && (
          <button className="btn" onClick={() => setForm("new")}>+ {t("newSchedule")}</button>
        )}
      </div>
      <p className="muted">{t("schedulesHint")}</p>
      <ErrorNote error={list.error} onRetry={() => list.refetch()} />
      {form !== null && (
        <ScheduleForm
          key={form}
          swarmId={swarmId}
          editing={form === "new" ? null : editing}
          keys={keys.data ?? []}
          onDone={() => setForm(null)}
        />
      )}
      {list.isSuccess && schedules.length === 0 && form === null && <p className="empty">{t("noSchedules")}</p>}
      <ul className="schedules">
        {schedules
          .filter((s) => s.id !== form)
          .map((schedule) => (
            <ScheduleRow
              key={schedule.id}
              swarmId={swarmId}
              schedule={schedule}
              canRun={canEdit}
              canEdit={mayManage(schedule)}
              onEdit={() => setForm(schedule.id)}
            />
          ))}
      </ul>
    </section>
  );
}
