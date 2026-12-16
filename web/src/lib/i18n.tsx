// Hebrew (right to left, the default) and English. Each string sits
// with both its versions, so neither language can miss one.
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";

export type Lang = "he" | "en";

export const S = {
  // Shell
  appName: ["SwarmForge Studio", "SwarmForge Studio"],
  skip: ["דילוג לתוכן", "Skip to content"],
  grpWork: ["עבודה", "Work"],
  grpConnections: ["חיבורים", "Connections"],
  grpOrg: ["ארגון", "Organization"],
  grpSystem: ["מערכת", "System"],
  navHome: ["בית", "Home"],
  navSwarms: ["נחילים", "Swarms"],
  navRuns: ["הרצות", "Runs"],
  navKeys: ["מפתחות מודלים", "Model keys"],
  navConnections: ["חיבורים", "Connections"],
  navAccount: ["החשבון שלי", "My account"],
  navMembers: ["חברים והזמנות", "Members and invitations"],
  navPolicy: ["מדיניות כלים", "Tool policy"],
  navAudit: ["יומן פעולות", "Audit log"],
  navDeployment: ["הגדרות המערכת", "System settings"],
  soon: ["בקרוב", "Soon"],
  find: ["חיפוש", "Search"],
  findPlaceholder: ["קפיצה לעמוד, נחיל או הגדרה…", "Jump to a page, swarm or setting…"],
  findNone: ["לא נמצא דבר", "Nothing found"],
  menu: ["תפריט", "Menu"],
  close: ["סגירה", "Close"],
  personalSpace: ["המרחב האישי", "Personal space"],
  switchSpace: ["מעבר בין מרחבים", "Switch space"],
  yourOrg: ["הארגון שלך", "Your organization"],
  theme: ["ערכת צבעים", "Theme"],
  themeAuto: ["לפי המכשיר", "Device"],
  themeLight: ["בהירה", "Light"],
  themeDark: ["כהה", "Dark"],
  language: ["שפה", "Language"],
  signOut: ["יציאה", "Sign out"],
  systemAdmin: ["מנהל מערכת", "System admin"],
  roleAdmin: ["מנהל", "Admin"],
  roleEditor: ["עורך", "Editor"],
  roleViewer: ["צופה", "Viewer"],
  // Sign-in
  signingIn: ["מתחברים…", "Signing in…"],
  signInFailed: ["הכניסה לא הצליחה", "Sign-in didn't work"],
  signInAgain: ["כניסה מחדש", "Sign in again"],
  notSetUp: [
    "הכניסה לממשק עוד לא הוגדרה בשרת הזה. מנהל המערכת מריץ את ההתקנה שוב כדי להגדיר אותה.",
    "Sign-in to the interface isn't set up on this server yet. The system admin runs the installer again to set it up.",
  ],
  // Common
  loading: ["טוען…", "Loading…"],
  save: ["שמירה", "Save"],
  saved: ["נשמר", "Saved"],
  cancel: ["ביטול", "Cancel"],
  delete: ["מחיקה", "Delete"],
  edit: ["עריכה", "Edit"],
  add: ["הוספה", "Add"],
  remove: ["הסרה", "Remove"],
  back: ["חזרה", "Back"],
  all: ["הכול", "All"],
  none: ["אין", "None"],
  yes: ["כן", "Yes"],
  error: ["משהו השתבש", "Something went wrong"],
  retry: ["לנסות שוב", "Try again"],
  readOnly: ["יש לך הרשאת צפייה בלבד במרחב הזה.", "You can only view in this space."],
  notFound: ["העמוד לא נמצא", "Page not found"],
  noAccess: ["אין לך גישה למרחב הזה.", "You have no access to this space."],
  name: ["שם", "Name"],
  description: ["תיאור", "Description"],
  created: ["נוצר", "Created"],
  updated: ["עודכן", "Updated"],
  status: ["מצב", "Status"],
  more: ["עוד", "More"],
  confirmDelete: ["למחוק את {name}?", "Delete {name}?"],
  // Home
  homeTitle: ["שלום, {name}", "Hello, {name}"],
  homeSub: ["מה קורה עכשיו ב{space}", "What's happening in {space}"],
  statActive: ["הרצות פעילות", "Active runs"],
  statSwarms: ["נחילים", "Swarms"],
  statFailed: ["נכשלו השבוע", "Failed this week"],
  statKeys: ["מפתחות מודלים", "Model keys"],
  recentRuns: ["הרצות אחרונות", "Recent runs"],
  allRuns: ["כל ההרצות", "All runs"],
  noRunsYet: ["עוד אין הרצות. אפשר להתחיל מנחיל.", "No runs yet. Start one from a swarm."],
  quickStart: ["התחלה מהירה", "Get started"],
  qsKey: ["להוסיף מפתח מודל", "Add a model key"],
  qsSwarm: ["ליצור נחיל ראשון", "Create a first swarm"],
  qsRun: ["להריץ משימה", "Run a task"],
  // Swarms
  swarmsTitle: ["נחילים", "Swarms"],
  swarmsSub: ["צוותים של סוכנים שעובדים יחד על משימה", "Teams of agents that work on a task together"],
  newSwarm: ["נחיל חדש", "New swarm"],
  noSwarms: ["עוד אין נחילים במרחב הזה.", "No swarms in this space yet."],
  agentsCount: ["{n} סוכנים", "{n} agents"],
  version: ["גרסה {n}", "Version {n}"],
  run: ["הרצה", "Run"],
  swarmName: ["שם הנחיל", "Swarm name"],
  maxSteps: ["מספר צעדים מרבי", "Most steps"],
  agents: ["סוכנים", "Agents"],
  agent: ["סוכן {n}", "Agent {n}"],
  addAgent: ["הוספת סוכן", "Add agent"],
  agentName: ["שם הסוכן", "Agent name"],
  model: ["מודל", "Model"],
  modelHint: [
    "כמו ‎ollama/llama3.1‎ או ‎anthropic/claude-…‎ (שם המודל אצל הספק)",
    "Like ollama/llama3.1 or anthropic/claude-… (the provider's model name)",
  ],
  prompt: ["הנחיות לסוכן", "Instructions for the agent"],
  tools: ["כלים", "Tools"],
  toolRounds: ["סבבי כלים מרביים", "Most tool rounds"],
  moveUp: ["למעלה", "Up"],
  moveDown: ["למטה", "Down"],
  toolBlocked: ["חסום במדיניות הארגון", "Blocked by the org's policy"],
  toolStale: ["אף worker לא דיווח עליו לאחרונה", "No worker has reported it lately"],
  noTools: ["אין כלים זמינים עדיין.", "No tools available yet."],
  changedElsewhere: [
    "מישהו אחר שינה את הנחיל בזמן שערכת. טענו את הגרסה החדשה; השינויים שלך לא נשמרו.",
    "Someone else changed this swarm while you were editing. The new version is loaded; your changes weren't saved.",
  ],
  deleteSwarmActive: [
    "אי אפשר למחוק נחיל שיש לו הרצות פעילות. אפשר לעצור אותן קודם.",
    "A swarm with active runs can't be deleted. Stop them first.",
  ],
  deleteSwarmWarn: [
    "הנחיל וכל ההרצות שלו יימחקו. אי אפשר לבטל.",
    "The swarm and all its runs are deleted. This can't be undone.",
  ],
  // Run
  newRun: ["הרצה חדשה", "New run"],
  task: ["המשימה", "Task"],
  taskHint: ["מה הנחיל צריך לעשות?", "What should the swarm do?"],
  keyToUse: ["מפתח מודל", "Model key"],
  defaultKey: ["ברירת המחדל של המרחב", "The space's default"],
  startRun: ["התחלת הרצה", "Start run"],
  // Runs
  runsTitle: ["הרצות", "Runs"],
  runsSub: ["כל ההרצות במרחב, מהחדשה לישנה", "Every run in this space, newest first"],
  mine: ["רק שלי", "Only mine"],
  searchRuns: ["חיפוש במשימות", "Search tasks"],
  swarm: ["נחיל", "Swarm"],
  started: ["התחילה", "Started"],
  noRuns: ["אין הרצות שמתאימות.", "No runs match."],
  loadMore: ["להציג עוד", "Show more"],
  shownOf: ["{shown} מתוך {total}", "{shown} of {total}"],
  st_pending: ["ממתינה", "Waiting"],
  st_running: ["רצה", "Running"],
  st_completed: ["הסתיימה", "Done"],
  st_failed: ["נכשלה", "Failed"],
  st_cancelled: ["נעצרה", "Stopped"],
  // Run view
  runTitle: ["הרצה של {swarm}", "Run of {swarm}"],
  stop: ["עצירה", "Stop"],
  stopConfirm: ["לעצור את ההרצה? הסוכן הנוכחי יפסיק באמצע.", "Stop the run? The current agent stops midway."],
  result: ["התוצאה", "Result"],
  errorLabel: ["השגיאה", "Error"],
  steps: ["מה קרה", "What happened"],
  live: ["בשידור חי", "Live"],
  noEvents: ["עוד אין אירועים.", "No events yet."],
  ev_agent_started: ["{agent} התחיל ({model})", "{agent} started ({model})"],
  ev_model_response: ["{agent} ענה", "{agent} answered"],
  ev_tool_call: ["{agent} קרא ל-{tool}", "{agent} called {tool}"],
  ev_tool_result: ["{tool}: {outcome}", "{tool}: {outcome}"],
  ev_agent_finished: ["{agent} סיים", "{agent} finished"],
  ev_agent_failed: ["{agent} נכשל", "{agent} failed"],
  ev_routed: ["הבא בתור: {next}", "Next up: {next}"],
  attempt: ["ניסיון {n}", "Attempt {n}"],
  startedBy: ["התחיל", "Started by"],
  you: ["את/ה", "You"],
  // Model keys
  keysTitle: ["מפתחות מודלים", "Model keys"],
  keysSub: [
    "מפתחות לספקי מודלים ושרתים מקומיים. נשמרים מוצפנים ולא מוצגים שוב.",
    "Keys for model providers and local servers. Kept encrypted and never shown again.",
  ],
  newKey: ["מפתח חדש", "New key"],
  noKeys: ["עוד אין מפתחות במרחב הזה.", "No keys in this space yet."],
  kind: ["סוג", "Kind"],
  kindApi: ["מפתח לספק בענן", "Cloud provider key"],
  kindLocal: ["שרת מקומי (Ollama, vLLM)", "Local server (Ollama, vLLM)"],
  provider: ["ספק", "Provider"],
  apiKey: ["המפתח", "The key"],
  apiBase: ["כתובת השרת", "Server address"],
  makeDefault: ["ברירת מחדל", "Default"],
  isDefault: ["ברירת המחדל", "The default"],
  check: ["בדיקה", "Check"],
  checkOk: ["עובד. מודלים: {models}", "Works. Models: {models}"],
  checkFail: ["לא עובד: {error}", "Doesn't work: {error}"],
  lastUsed: ["שימוש אחרון", "Last used"],
  never: ["אף פעם", "Never"],
  keyReplace: ["מפתח חדש (ריק: נשאר הקיים)", "New key (empty: keep the current one)"],
  // Connections
  connTitle: ["חיבורים", "Connections"],
  connSub: [
    "החשבונות שלך בשירותים אחרים, והחיבורים של הארגון",
    "Your accounts in other services, and the organization's connections",
  ],
  myConnections: ["החשבונות שלי", "My accounts"],
  connect: ["חיבור", "Connect"],
  disconnect: ["ניתוק", "Disconnect"],
  syncNow: ["לבדוק עדכונים", "Check for updates"],
  synced: ["{n} עדכונים חדשים", "{n} new updates"],
  notConfigured: ["לא הוגדר בשרת", "Not set up on the server"],
  connectedAs: ["מחובר כ-{name}", "Connected as {name}"],
  updates: ["עדכונים אחרונים", "Latest updates"],
  noUpdates: ["אין עדכונים.", "No updates."],
  orgConnections: ["חיבורי הארגון", "The organization's connections"],
  orgConnectionsHint: [
    "GitHub, Slack ו-webhooks שהארגון מחבר. הוספה ושינוי יגיעו בעמודי הארגון.",
    "GitHub, Slack and webhooks the organization connects. Adding and changing them comes with the organization pages.",
  ],
  noOrgConnections: ["לארגון אין חיבורים.", "The organization has no connections."],
  connectedBack: ["החיבור ל-{provider} הושלם.", "Connected to {provider}."],
  confirmConnect: ["לחבר את החשבון {name} ב-{provider}?", "Connect the account {name} on {provider}?"],
  connectFailed: ["החיבור ל-{provider} לא הצליח: {error}", "Connecting to {provider} didn't work: {error}"],
  // Account
  accountTitle: ["החשבון שלי", "My account"],
  accountSub: ["סיסמה, אימות דו-שלבי ומקומות מחוברים", "Password, two-step sign-in and signed-in places"],
  accountNotConfigured: [
    "השרת עוד לא מחובר לניהול המשתמשים ב-Zitadel, אז את הדברים האלה משנים כרגע במסוף של Zitadel.",
    "The server isn't connected to Zitadel's user management yet, so these are changed in Zitadel's console for now.",
  ],
  profile: ["פרטים", "Details"],
  loginName: ["שם כניסה", "Sign-in name"],
  email: ["דואר", "Email"],
  verified: ["מאומת", "Verified"],
  notVerified: ["לא מאומת", "Not verified"],
  password: ["סיסמה", "Password"],
  currentPassword: ["הסיסמה הנוכחית", "Current password"],
  newPassword: ["סיסמה חדשה", "New password"],
  repeatPassword: ["שוב את הסיסמה החדשה", "New password again"],
  passwordsDiffer: ["הסיסמאות לא זהות", "The passwords differ"],
  passwordShort: ["לפחות 8 תווים", "At least 8 characters"],
  changePassword: ["החלפת סיסמה", "Change password"],
  passwordChanged: ["הסיסמה הוחלפה", "Password changed"],
  wrongPassword: ["הסיסמה הנוכחית לא נכונה", "The current password is wrong"],
  noPassword: [
    "לחשבון אין סיסמה: הכניסה דרך מערכת זהויות אחרת.",
    "This account has no password: it signs in through another identity system.",
  ],
  totp: ["אימות דו-שלבי באפליקציה", "Two-step sign-in with an app"],
  totpOn: ["פעיל", "On"],
  totpOff: ["לא פעיל", "Off"],
  totpAdd: ["הפעלה", "Turn on"],
  totpRemove: ["כיבוי", "Turn off"],
  totpScan: [
    "סורקים את הקוד באפליקציית אימות (Google Authenticator, Microsoft Authenticator, 1Password) ומקלידים את הקוד שהיא מציגה.",
    "Scan the code with an authenticator app (Google Authenticator, Microsoft Authenticator, 1Password) and type the code it shows.",
  ],
  totpSecret: ["או מקלידים את המפתח:", "Or type the key:"],
  totpCode: ["הקוד מהאפליקציה", "The code from the app"],
  totpVerify: ["אישור", "Confirm"],
  totpDone: ["האימות הדו-שלבי פעיל", "Two-step sign-in is on"],
  totpRemoveHint: ["לכיבוי מקלידים את הסיסמה.", "Type your password to turn it off."],
  totpRemoved: ["האימות הדו-שלבי כבוי", "Two-step sign-in is off"],
  otherMethods: ["דרכי כניסה נוספות: {list}", "Other ways in: {list}"],
  places: ["מקומות מחוברים", "Signed-in places"],
  placesHint: ["דפדפנים ומכשירים שמחוברים כרגע לחשבון.", "Browsers and devices signed in to the account now."],
  signOutPlace: ["ניתוק", "Sign out"],
  noPlaces: ["אין מקומות מחוברים.", "No signed-in places."],
  unknownDevice: ["מכשיר לא ידוע", "Unknown device"],
  lastActive: ["פעיל לאחרונה", "Last active"],
  passkeysInZitadel: [
    "מפתחות גישה (passkeys) ומפתחות אבטחה מוסיפים במסוף של Zitadel.",
    "Passkeys and security keys are added in Zitadel's console.",
  ],
  openZitadel: ["פתיחת המסוף", "Open the console"],
  m_passkey: ["מפתח גישה", "Passkey"],
  m_identity_provider: ["מערכת זהויות", "Identity system"],
  m_security_key: ["מפתח אבטחה", "Security key"],
  m_sms_code: ["קוד ב-SMS", "Text message code"],
  m_email_code: ["קוד בדואר", "Email code"],
  thisPlace: ["המקום הזה", "This place"],
} satisfies Record<string, [string, string]>;

export type Key = keyof typeof S;

export function translate(lang: Lang, key: Key, vars?: Record<string, string | number>): string {
  let text = S[key][lang === "he" ? 0 : 1];
  if (vars) {
    for (const [name, value] of Object.entries(vars)) {
      text = text.split(`{${name}}`).join(String(value));
    }
  }
  return text;
}

interface I18n {
  lang: Lang;
  setLang: (lang: Lang) => void;
  t: (key: Key, vars?: Record<string, string | number>) => string;
  dateTime: (iso: string | null | undefined) => string;
  relative: (iso: string | null | undefined) => string;
}

const Ctx = createContext<I18n | null>(null);

export function initialLang(): Lang {
  const saved = localStorage.getItem("sf.lang");
  if (saved === "he" || saved === "en") return saved;
  return "he";
}

export function I18nProvider({ children, lang: fixed }: { children: ReactNode; lang?: Lang }) {
  const [lang, setLangState] = useState<Lang>(fixed ?? initialLang);
  useEffect(() => {
    document.documentElement.lang = lang;
    document.documentElement.dir = lang === "he" ? "rtl" : "ltr";
  }, [lang]);
  const setLang = useCallback((next: Lang) => {
    localStorage.setItem("sf.lang", next);
    setLangState(next);
  }, []);
  const value = useMemo<I18n>(() => {
    const locale = lang === "he" ? "he-IL" : "en-GB";
    const dtf = new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" });
    const rtf = new Intl.RelativeTimeFormat(locale, { numeric: "auto" });
    return {
      lang,
      setLang,
      t: (key, vars) => translate(lang, key, vars),
      dateTime: (iso) => (iso ? dtf.format(new Date(iso)) : ""),
      relative: (iso) => {
        if (!iso) return "";
        const seconds = (new Date(iso).getTime() - Date.now()) / 1000;
        const abs = Math.abs(seconds);
        if (abs < 60) return rtf.format(Math.round(seconds), "second");
        if (abs < 3600) return rtf.format(Math.round(seconds / 60), "minute");
        if (abs < 86400) return rtf.format(Math.round(seconds / 3600), "hour");
        if (abs < 86400 * 30) return rtf.format(Math.round(seconds / 86400), "day");
        return dtf.format(new Date(iso));
      },
    };
  }, [lang, setLang]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useI18n(): I18n {
  const value = useContext(Ctx);
  if (!value) throw new Error("useI18n outside I18nProvider");
  return value;
}
