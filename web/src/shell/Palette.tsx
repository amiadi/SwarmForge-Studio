// The ⌘K / Ctrl+K search: jump to any page or swarm by typing, or do
// one of the actions this person may do (shell/paletteActions.ts).
import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../lib/api";
import { useI18n } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { Swarm } from "../lib/types";
import { spaceLabel } from "./Layout";
import { GROUPS } from "./nav";
import type { NavItem } from "./nav";
import { paletteActions } from "./paletteActions";
import { applyTheme } from "./theme";

interface Entry {
  label: string;
  hint: string;
  go: () => void;
}

export function Palette({
  items,
  onClose,
  adminMode = false,
  onAdminMode,
}: {
  items: NavItem[];
  onClose: () => void;
  adminMode?: boolean;
  onAdminMode?: (on: boolean) => void;
}) {
  const { t, lang, setLang } = useI18n();
  const session = useSession();
  const navigate = useNavigate();
  const [query, setQuery] = useState("");
  const [highlight, setHighlight] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const swarms = useQuery({ queryKey: ["swarms"], queryFn: () => api<Swarm[]>("/v1/swarms") });

  useEffect(() => input.current?.focus(), []);

  const entries = useMemo<Entry[]>(() => {
    const pages: Entry[] = items
      .filter((i) => !i.soon)
      .map((i) => ({
        label: i.text ?? t(i.label),
        hint: t(GROUPS.find((g) => g.id === i.group)?.label ?? "grpWork"),
        go: () => (i.external ? window.location.assign(i.to) : navigate(i.to)),
      }));
    const extra: Entry[] = [
      { label: t("newSwarm"), hint: t("navSwarms"), go: () => navigate("/swarms/new") },
      { label: t("navAccount"), hint: t("password"), go: () => navigate("/account") },
    ];
    const swarmEntries: Entry[] = (swarms.data ?? []).map((s) => ({
      label: s.name,
      hint: t("swarm"),
      go: () => navigate(`/swarms/${s.id}`),
    }));
    const actions: Entry[] = paletteActions({
      canEdit: session.canEdit,
      isAdmin: session.isAdmin,
      isPersonal: session.isPersonal,
      systemAdmin: Boolean(session.me?.system_admin),
      adminMode,
      spaces: session.spaces,
      currentSpace: session.current?.id,
      spaceName: (space) => spaceLabel(space, t),
    }).map((action) => ({
      label: typeof action.label === "string" ? t(action.label) : t(action.label.key, action.label.vars),
      hint: t(action.hint),
      go: () => {
        const effect = action.effect;
        if (action.to) navigate(action.to);
        else if (effect === "adminOn" || effect === "adminOff") onAdminMode?.(effect === "adminOn");
        else if (effect === "themeDark" || effect === "themeLight") applyTheme(effect === "themeDark" ? "dark" : "light");
        else if (effect === "language") setLang(lang === "he" ? "en" : "he");
        else if (effect && typeof effect === "object") session.setSpace(effect.space);
      },
    }));
    // Pages first, so typing a page's name lands on it; then actions.
    const all = [...pages, ...extra, ...actions, ...swarmEntries];
    const q = query.trim().toLowerCase();
    return q ? all.filter((e) => `${e.label} ${e.hint}`.toLowerCase().includes(q)) : all;
  }, [items, swarms.data, query, t, navigate, session, adminMode, onAdminMode, lang, setLang]);

  const choose = (entry: Entry | undefined) => {
    if (!entry) return;
    onClose();
    entry.go();
  };

  return (
    <div className="palette" role="dialog" aria-modal="true" aria-label={t("find")} onMouseDown={onClose}>
      <div className="box glass" onMouseDown={(e) => e.stopPropagation()}>
        <input
          ref={input}
          dir="auto"
          value={query}
          placeholder={t("findPlaceholder")}
          aria-label={t("find")}
          onChange={(e) => {
            setQuery(e.target.value);
            setHighlight(0);
          }}
          onKeyDown={(e) => {
            if (e.key === "Escape") onClose();
            else if (e.key === "ArrowDown") {
              e.preventDefault();
              setHighlight((h) => Math.min(h + 1, entries.length - 1));
            } else if (e.key === "ArrowUp") {
              e.preventDefault();
              setHighlight((h) => Math.max(h - 1, 0));
            } else if (e.key === "Enter") choose(entries[highlight]);
          }}
        />
        <ul role="listbox">
          {entries.length === 0 && <li className="empty">{t("findNone")}</li>}
          {entries.map((entry, i) => (
            <li key={`${entry.hint}-${entry.label}-${i}`} role="option" aria-selected={i === highlight}>
              <button className={i === highlight ? "hl" : ""} onClick={() => choose(entry)}>
                <span>{entry.label}</span>
                <small>{entry.hint}</small>
              </button>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
