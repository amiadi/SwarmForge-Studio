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

// Glass surfaces follow the device ("auto") unless the user turns
// transparency off; Safari and Firefox don't report the device's own
// setting to pages, so this switch is the way to get solid surfaces there.
export type Transparency = "auto" | "off";

export function loadTransparency(): Transparency {
  return localStorage.getItem("sf.transparency") === "off" ? "off" : "auto";
}

export function applyTransparency(value: Transparency): void {
  if (value === "off") document.documentElement.dataset.transparency = "off";
  else delete document.documentElement.dataset.transparency;
  localStorage.setItem("sf.transparency", value);
}
<<<<<<< HEAD

// The side menu: "auto" shows it in full on wide screens and as a strip of
// icons between 901 and 1200 pixels; the user can pin either form.
export type NavMode = "auto" | "rail" | "wide";

export function loadNavMode(): NavMode {
  const saved = localStorage.getItem("sf.nav");
  return saved === "rail" || saved === "wide" ? saved : "auto";
}

export function saveNavMode(mode: NavMode): void {
  localStorage.setItem("sf.nav", mode);
}
=======
>>>>>>> origin/main
