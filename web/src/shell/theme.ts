export type Theme = "auto" | "light" | "dark";

export function loadTheme(): Theme {
  const saved = localStorage.getItem("sf.theme");
  return saved === "light" || saved === "dark" ? saved : "auto";
}

export function applyTheme(theme: Theme): void {
  if (theme === "auto") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = theme;
  localStorage.setItem("sf.theme", theme);
}
