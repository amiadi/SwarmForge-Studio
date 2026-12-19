// The frame around every page: the side menu (a drawer on phones, with
// a bottom bar), the space switcher, the user's menu and the search.
import { useEffect, useRef, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { loadConfig, signOut } from "../lib/auth";
import { useI18n } from "../lib/i18n";
import type { Lang } from "../lib/i18n";
import { useSession } from "../lib/session";
import type { Space } from "../lib/types";
import { Icon } from "./icons";
import { GROUPS, visibleNav } from "./nav";
import { PageBoundary } from "./PageBoundary";
import { Palette } from "./Palette";
import { applyTheme, applyTransparency, loadTheme, loadTransparency } from "./theme";
import type { Theme, Transparency } from "./theme";

function initials(text: string): string {
  const words = text.trim().split(/\s+/).filter(Boolean);
  return (words[0]?.[0] ?? "?").toUpperCase() + (words[1]?.[0] ?? "").toUpperCase();
}

export function spaceLabel(space: Space | undefined, t: (k: "personalSpace") => string): string {
  if (!space) return "";
  return space.personal ? t("personalSpace") : space.name;
}

function useOutsideClose(open: boolean, close: () => void) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) close();
    };
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && close();
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open, close]);
  return ref;
}

function SpaceSwitcher() {
  const { t } = useI18n();
  const session = useSession();
  const [open, setOpen] = useState(false);
  const ref = useOutsideClose(open, () => setOpen(false));
  const current = session.current;
  const roleName = (roles: string[]) =>
    roles.includes("admin") ? t("roleAdmin") : roles.includes("editor") ? t("roleEditor") : roles.length ? t("roleViewer") : "";
  return (
    <div ref={ref} className="rel">
      <button
        className="sw"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={t("switchSpace")}
        onClick={() => setOpen((o) => !o)}
      >
        <span className="lg">{initials(spaceLabel(current, t) || "S")}</span>
        <span className="grow">
          {spaceLabel(current, t) || t("appName")}
          <small>{current?.personal ? t("appName") : roleName(current?.roles ?? [])}</small>
        </span>
        <Icon name="chevron" />
      </button>
      {open && (
        <div className="menu down" role="menu">
          <div className="lbl">{t("switchSpace")}</div>
          {session.spaces.map((space) => (
            <button
              key={space.id}
              role="menuitemradio"
              aria-checked={space.id === current?.id}
              aria-current={space.id === current?.id}
              onClick={() => {
                setOpen(false);
                if (space.id !== current?.id) session.setSpace(space.id);
              }}
            >
              <span className="av">{initials(spaceLabel(space, t))}</span>
              <span>
                {spaceLabel(space, t)}
                <small>{space.home && !space.personal ? t("yourOrg") : roleName(space.roles)}</small>
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function UserMenu() {
  const { t, lang, setLang } = useI18n();
  const session = useSession();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [theme, setTheme] = useState<Theme>(loadTheme);
  const ref = useOutsideClose(open, () => setOpen(false));
  const [transparency, setTransparency] = useState<Transparency>(loadTransparency);
  const pickTheme = (next: Theme) => {
    applyTheme(next);
    setTheme(next);
  };
  const pickTransparency = (next: Transparency) => {
    applyTransparency(next);
    setTransparency(next);
  };
  return (
    <div className="me" ref={ref}>
      <span className="av" aria-hidden="true">
        {initials(session.displayName || "?")}
      </span>
      <span className="who">{session.displayName}</span>
      {session.me?.system_admin && <span className="sysmark">{t("systemAdmin")}</span>}
      <button className="iconbtn" aria-haspopup="menu" aria-expanded={open} aria-label={t("more")} onClick={() => setOpen((o) => !o)}>
        ⋯
      </button>
      {open && (
        <div className="menu up" role="menu">
          <button
            role="menuitem"
            onClick={() => {
              setOpen(false);
              navigate("/account");
            }}
          >
            {t("navAccount")}
          </button>
          <hr />
          <div className="lbl">{t("theme")}</div>
          <div className="seg inmenu">
            {(["auto", "light", "dark"] as Theme[]).map((option) => (
              <button key={option} aria-pressed={theme === option} onClick={() => pickTheme(option)}>
                {t(option === "auto" ? "themeAuto" : option === "light" ? "themeLight" : "themeDark")}
              </button>
            ))}
          </div>
          <div className="lbl">{t("transparency")}</div>
          <div className="seg inmenu">
            {(["auto", "off"] as Transparency[]).map((option) => (
              <button key={option} aria-pressed={transparency === option} onClick={() => pickTransparency(option)}>
                {t(option === "auto" ? "transparencyAuto" : "transparencyOff")}
              </button>
            ))}
          </div>
          <div className="lbl">{t("language")}</div>
          <div className="seg inmenu">
            {(["he", "en"] as Lang[]).map((option) => (
              <button key={option} aria-pressed={lang === option} onClick={() => setLang(option)}>
                {option === "he" ? "עברית" : "English"}
              </button>
            ))}
          </div>
          <hr />
          <button role="menuitem" onClick={async () => signOut(await loadConfig())}>
            {t("signOut")}
          </button>
        </div>
      )}
    </div>
  );
}

export function Layout() {
  const { t } = useI18n();
  const session = useSession();
  const location = useLocation();
  const [drawer, setDrawer] = useState(false);
  const [palette, setPalette] = useState(false);
  const items = visibleNav({
    isAdmin: session.isAdmin,
    isPersonal: session.isPersonal,
    systemAdmin: Boolean(session.me?.system_admin),
  });

  useEffect(() => setDrawer(false), [location.pathname]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPalette((p) => !p);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  const isMac = /Mac|iPhone|iPad/.test(navigator.platform);
  return (
    <div className={`app${drawer ? " open" : ""}`}>
      <a className="skip" href="#main">
        {t("skip")}
      </a>
      <nav className="side" aria-label={t("menu")}>
        <SpaceSwitcher />
        <button className="find" onClick={() => setPalette(true)}>
          <Icon name="search" />
          {t("find")}
          <kbd>{isMac ? "⌘K" : "Ctrl K"}</kbd>
        </button>
        {GROUPS.map((group) => {
          const groupItems = items.filter((i) => i.group === group.id);
          if (!groupItems.length) return null;
          return (
            <div key={group.id} role="group" aria-labelledby={`grp-${group.id}`}>
              <div className="grp" id={`grp-${group.id}`}>
                {t(group.label)}
              </div>
              {groupItems.map((item) =>
                item.external ? (
                  <a key={item.to} href={item.to}>
                    <Icon name={item.icon} />
                    {t(item.label)}
                  </a>
                ) : item.soon ? (
                  <a key={item.to} className="off" aria-disabled="true">
                    <Icon name={item.icon} />
                    {t(item.label)}
                    <span className="soon">{t("soon")}</span>
                  </a>
                ) : (
                  <NavLink key={item.to} to={item.to} end={item.to === "/"}>
                    <Icon name={item.icon} />
                    {t(item.label)}
                  </NavLink>
                ),
              )}
            </div>
          );
        })}
        <UserMenu />
      </nav>
      <div className="drawer-bg" onClick={() => setDrawer(false)} />
      <div>
        <div className="topbar">
          <button className="iconbtn" aria-label={t("menu")} onClick={() => setDrawer(true)}>
            <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2">
              <path d="M4 6h16M4 12h16M4 18h16" />
            </svg>
          </button>
          <strong>{spaceLabel(session.current, t) || t("appName")}</strong>
        </div>
        <main id="main" tabIndex={-1}>
          <PageBoundary key={location.pathname}>
            <Outlet />
          </PageBoundary>
        </main>
      </div>
      <nav className="mbar glass" aria-label={t("menu")}>
        {items
          .filter((i) => i.mobile)
          .map((item) => (
            <NavLink key={item.to} to={item.to} end={item.to === "/"}>
              <Icon name={item.icon} />
              {t(item.label)}
            </NavLink>
          ))}
        <button onClick={() => setPalette(true)}>
          <Icon name="search" />
          {t("find")}
        </button>
      </nav>
      {palette && <Palette items={items} onClose={() => setPalette(false)} />}
    </div>
  );
}
