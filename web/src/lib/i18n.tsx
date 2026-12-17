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
  navMail: ["דואר", "Mail"],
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
  pageFailed: ["משהו בעמוד הזה נכשל", "Something on this page failed"],
  pageFailedHint: [
    "שאר הממשק עובד. אפשר לטעון את העמוד מחדש או לעבור לעמוד אחר.",
    "The rest of the interface still works. Reload the page or go to another one.",
  ],
  reloadPage: ["לטעון מחדש", "Reload"],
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
    "ספק/מודל, כמו ‎openai/llama3.2:latest‎ (שרת מקומי) או ‎anthropic/claude-…‎",
    "provider/model, like openai/llama3.2:latest (a local server) or anthropic/claude-…",
  ],
  modelNeedsPrefix: [
    "צריך לציין גם את הספק: ספק/מודל, כמו ‎openai/llama3.2:latest‎",
    "Name the provider too: provider/model, like openai/llama3.2:latest",
  ],
  pickModel: ["בחירת מודל…", "Choose a model…"],
  otherModel: ["מודל אחר (הקלדה)", "Another model (type it)"],
  serverModelHint: [
    "המודלים שהשרתים המקומיים ששמרת מציעים עכשיו. בהרצה, בחרו את המפתח של אותו שרת.",
    "The models your saved local servers offer now. When you run, pick that server's key.",
  ],
  serverModelsLoading: ["טוען את רשימת המודלים מהשרתים המקומיים…", "Loading the local servers' models…"],
  serverModelsFailed: [
    "לא הצלחתי לקרוא את רשימת המודלים מ-{name}: {error}",
    "Couldn't read the model list from {name}: {error}",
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
  st_succeeded: ["הסתיימה", "Done"],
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
  // Mail
  mailTitle: ["דואר", "Mail"],
  mailSub: [
    "תיבת הדואר שהסוכנים במרחב הזה שולחים וקוראים ממנה. הסיסמה נשמרת מוצפנת ולא מוצגת שוב.",
    "The mailbox this space's agents send and read mail with. The password is kept encrypted and never shown again.",
  ],
  mailNone: ["עוד לא נשמרה תיבת דואר במרחב הזה.", "No mailbox is saved in this space yet."],
  mailViewOnly: ["רק מנהל יכול לשנות את הגדרות הדואר.", "Only an admin can change the mail settings."],
  mailIdentity: ["החשבון", "Account"],
  mailFrom: ["כתובת השולח", "From address"],
  mailDisplayName: ["שם השולח", "Sender name"],
  mailUsername: ["שם משתמש (ריק: כתובת השולח)", "User name (empty: the from address)"],
  mailPassword: ["סיסמה או סיסמת אפליקציה", "Password or app password"],
  mailPasswordReplace: ["סיסמה חדשה (ריק: נשארת הקיימת)", "New password (empty: keep the current one)"],
  mailPasswordSaved: ["סיסמה שמורה: {hint}", "Saved password: {hint}"],
  mailSending: ["שליחה (SMTP)", "Sending (SMTP)"],
  mailReading: ["קריאה (IMAP)", "Reading (IMAP)"],
  mailHost: ["שרת", "Server"],
  mailImapHost: ["שרת IMAP", "IMAP server"],
  mailPort: ["פורט", "Port"],
  mailSecurity: ["הצפנה", "Encryption"],
  secStarttls: ["STARTTLS", "STARTTLS"],
  secTls: ["TLS מההתחלה", "TLS from the start"],
  secNone: ["בלי הצפנה", "None"],
  mailSendEnabled: ["הסוכנים יכולים לשלוח דואר", "Agents can send mail"],
  mailAllowlist: ["נמענים מורשים", "Allowed recipients"],
  mailAllowlistHint: [
    "כתובת אחת בכל שורה, או ‎@domain.com לכל הדומיין. נמען שלא ברשימה – ההודעה לא נשלחת בכלל.",
    "One address per line, or @domain.com for a whole domain. If any recipient isn't listed, nothing is sent.",
  ],
  mailReadEnabled: ["הסוכנים יכולים לקרוא דואר (קריאה בלבד)", "Agents can read mail (read-only)"],
  mailFolder: ["תיקייה", "Folder"],
  mailCheckConn: ["בדיקת חיבור", "Check connection"],
  mailCheckOk: ["עובד", "Works"],
  mailConfirmDelete: ["למחוק את תיבת הדואר {name}?", "Delete the mailbox {name}?"],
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
    "GitHub, Slack ו-webhooks שמפעילים נחילים של הארגון או מקבלים מהם תוצאות.",
    "GitHub, Slack and webhooks that start the organization's swarms or receive their results.",
  ],
  noOrgConnections: ["לארגון אין חיבורים.", "The organization has no connections."],
  connectedBack: ["החיבור ל-{provider} הושלם.", "Connected to {provider}."],
  confirmConnect: ["לחבר את החשבון {name} ב-{provider}?", "Connect the account {name} on {provider}?"],
  connectFailed: ["החיבור ל-{provider} לא הצליח: {error}", "Connecting to {provider} didn't work: {error}"],
  // Personal API keys (Account page; all of an org's on the Members page)
  apiKeys: ["מפתחות API", "API keys"],
  apiKeysHint: [
    "מפתח API פועל בשמך מסקריפטים וכלים, במרחב הזה בלבד ובתפקיד שבחרת (לא מעל התפקיד שלך). מפתח לא יכול לנהל מפתחות, חברים, תפקידים או את הכניסה לחשבון, ואינו מנהל מערכת.",
    "An API key acts as you from scripts and tools, in this space only and with the role you choose (no higher than yours). A key can't manage keys, members, roles or your sign-in, and is never a system admin.",
  ],
  apiKeyNew: ["מפתח חדש", "New key"],
  apiKeyName: ["שם המפתח", "Key name"],
  apiKeyRole: ["תפקיד", "Role"],
  apiKeyDays: ["תוקף (ימים, עד 365)", "Expires after (days, up to 365)"],
  apiKeyCreate: ["יצירת מפתח", "Create key"],
  apiKeyShownOnce: [
    "זה המפתח – העתיקו אותו עכשיו. לא תוכלו לראות אותו שוב.",
    "Here is your key. Copy it now: you won't see it again.",
  ],
  apiKeyDone: ["סיימתי", "Done"],
  apiKeyNone: ["אין עדיין מפתחות API.", "No API keys yet."],
  apiKeyRevoke: ["ביטול המפתח", "Revoke"],
  apiKeyConfirmRevoke: [
    "לבטל את המפתח {name}? סקריפטים שמשתמשים בו יפסיקו לעבוד.",
    "Revoke the key {name}? Scripts that use it stop working.",
  ],
  apiKeyExpires: ["בתוקף עד {date}", "Expires {date}"],
  apiKeyLastUsed: ["שימוש אחרון {when}", "Last used {when}"],
  apiKeyNeverUsed: ["טרם נעשה בו שימוש", "Not used yet"],
  apiKeyRevoked: ["בוטל", "Revoked"],
  apiKeyExpired: ["פג תוקף", "Expired"],
  apiKeyOwner: ["בעלים: {user}", "Owner: {user}"],
  apiKeysOrg: ["כל מפתחות ה-API בארגון", "All API keys in the organization"],
  apiKeysOrgHint: [
    "מפתחות של כל החברים בארגון. מנהל יכול לבטל כל אחד מהם. הורדת תפקיד או הסרת חבר כאן מבטלת את המפתחות שלו שמעל התפקיד החדש.",
    "Every member's keys in this organization. An admin can revoke any of them. Lowering a member's role or removing them here revokes their keys above the new role.",
  ],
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
  orgOnlyPage: [
    "העמוד הזה שייך לארגון. במרחב האישי אין חברים, מדיניות כלים או יומן משותף.",
    "This page belongs to an organization. A personal space has no members, tool policy or shared log.",
  ],
  adminOnlyPage: ["רק מנהלי הארגון רואים את העמוד הזה.", "Only the organization's admins see this page."],
  // Organization connections
  addConnection: ["חיבור חדש", "New connection"],
  connKind: ["סוג החיבור", "Connection kind"],
  kind_github: ["GitHub: סקירת בקשות מיזוג", "GitHub: pull request reviews"],
  kind_slack: ["Slack: הפעלה מתוך Slack", "Slack: start from Slack"],
  kind_webhook_inbound: ["webhook נכנס: מערכת אחרת מפעילה נחיל", "Incoming webhook: another system starts a swarm"],
  kind_webhook_outbound: ["webhook יוצא: הודעה כשהרצה מסתיימת", "Outgoing webhook: a call when a run ends"],
  connSwarm: ["הנחיל שמטפל", "The swarm that handles it"],
  connKey: ["מפתח המודל להרצות", "Model key for the runs"],
  ghToken: ["טוקן של GitHub", "GitHub token"],
  ghWebhookSecret: ["סוד ה-webhook", "Webhook secret"],
  ghWebhookSecretHint: [
    "נוצר כאן באקראי. מדביקים אותו בהגדרות ה-webhook ב-GitHub יחד עם הכתובת.",
    "Made up here at random. Paste it into GitHub's webhook settings with the address.",
  ],
  slackBotToken: ["טוקן הבוט (xoxb-…)", "Bot token (xoxb-…)"],
  slackSigning: ["Signing secret", "Signing secret"],
  callbackUrl: ["הכתובת לקריאה", "Address to call"],
  connCreated: ["החיבור {name} נוסף.", "The connection {name} was added."],
  connSetUrl: ["את הכתובת הזאת מגדירים בצד השני:", "Set this address on the other side:"],
  connUrlOnce: [
    "הכתובת כוללת סוד ומוצגת רק עכשיו. שמרו אותה במקום בטוח.",
    "The address holds a secret and is shown only now. Keep it somewhere safe.",
  ],
  copy: ["העתקה", "Copy"],
  copied: ["הועתק", "Copied"],
  noSwarmsForConn: ["צריך קודם נחיל אחד לפחות.", "You need a swarm first."],
  // Members
  membersTitle: ["חברים והזמנות", "Members and invitations"],
  membersSub: ["מי בארגון ומה התפקיד של כל אחד", "Who is in the organization and what each person's role is"],
  membersNotConfigured: [
    "השרת עוד לא מחובר לניהול המשתמשים ב-Zitadel, אז כרגע מזמינים ומשנים תפקידים במסוף של Zitadel.",
    "The server isn't connected to Zitadel's user management yet, so for now invitations and roles are handled in Zitadel's console.",
  ],
  invite: ["הזמנה", "Invite"],
  inviteTitle: ["הזמנת אדם לארגון", "Invite someone to the organization"],
  givenName: ["שם פרטי", "First name"],
  familyName: ["שם משפחה", "Last name"],
  role: ["תפקיד", "Role"],
  roleHint: [
    "צופה רואה בלבד. עורך בונה נחילים ומריץ. מנהל גם מזמין, קובע מדיניות ורואה את היומן.",
    "A viewer only looks. An editor builds and runs swarms. An admin also invites, sets policy and reads the log.",
  ],
  sendInvite: ["שליחת הזמנה", "Send invitation"],
  inviteSent: ["נשלחה הזמנה ל-{email}.", "An invitation went to {email}."],
  inviteGranted: [
    "ל-{email} כבר היה חשבון בארגון, ועכשיו יש לו/ה גישה.",
    "{email} already had an account in the organization and now has access.",
  ],
  inviteLink: [
    "השרת לא שולח דואר, אז את הקישור הזה שולחים ל-{email} בעצמכם. הוא תקף לפעם אחת.",
    "The server doesn't send mail, so send this link to {email} yourself. It works once.",
  ],
  notActive: ["לא פעיל", "Not active"],
  resendInvite: ["שליחת ההזמנה שוב", "Send invitation again"],
  inviteResent: ["ההזמנה נשלחה שוב.", "The invitation went out again."],
  removeMember: ["הסרה מהארגון", "Remove from the organization"],
  removeWarn: [
    "{name} מאבד/ת את הגישה לארגון. החשבון עצמו נשאר.",
    "{name} loses access to the organization. The account itself stays.",
  ],
  alsoDeleteUser: [
    "למחוק גם את החשבון (רק לחשבון שנוצר בארגון הזה)",
    "Also delete the account (only for an account made in this organization)",
  ],
  handover: ["העברת הניהול", "Hand over admin"],
  handoverTitle: ["להעביר את ניהול הארגון ל-{name}", "Make {name} the organization's admin"],
  handoverKeep: ["התפקיד שנשאר לך", "The role you keep"],
  handoverWarn: [
    "{name} יקבל/תקבל תפקיד מנהל, ואת/ה תרד/י לתפקיד שבחרת. רק מנהל יוכל להחזיר לך את הניהול.",
    "{name} becomes an admin and you move to the role you chose. Only an admin can give admin back to you.",
  ],
  handedOver: [
    "{name} מנהל/ת עכשיו את הארגון, והתפקיד שלך הוא {role}. התפקיד החדש חל אחרי כניסה מחדש.",
    "{name} now runs the organization and your role is {role}. Your new role applies after you sign in again.",
  ],
  roleNowApplies: [
    "שינוי תפקיד חל על אדם בכניסה הבאה שלו לממשק.",
    "A role change applies the next time that person signs in.",
  ],
  ownRoleHint: ["את התפקיד שלך משנים בהעברת הניהול.", "Change your own role by handing over admin."],
  noMembers: ["אין חברים בארגון.", "The organization has no members."],
  // Tool policy
  policyTitle: ["מדיניות כלים", "Tool policy"],
  policySub: [
    "אילו כלים הסוכנים של הארגון רשאים להפעיל, ובאילו גבולות",
    "Which tools the organization's agents may use, and within which limits",
  ],
  policyNone: ["אין מדיניות: כל כלי מותר.", "No policy: every tool is allowed."],
  policyChanged: ["שונתה {when}", "Changed {when}"],
  whichTools: ["אילו כלים מותרים", "Which tools are allowed"],
  anyTool: ["כל כלי", "Any tool"],
  onlyTheseTools: ["רק הכלים ברשימה", "Only the tools in the list"],
  toolPatterns: [
    "שורה לכל כלי. כוכבית מתאימה לכל דבר, כמו slack_*",
    "One per line. An asterisk matches anything, like slack_*",
  ],
  deniedTools: ["כלים אסורים תמיד (גובר על הרשימה שלמעלה)", "Never allowed (wins over the list above)"],
  toolsHere: ["הכלים שמותקנים כרגע:", "Tools installed now:"],
  deniedPerms: ["יכולות שאף כלי לא רשאי שיהיו לו", "Capabilities no tool may have"],
  deniedPermsHint: [
    "היכולות הן מה שכותב הכלי מצהיר עליו. ארגז החול של השרת אוכף בנפרד.",
    "These are what a tool's author declares. The server's sandbox enforces separately.",
  ],
  perm_network: ["גישה לרשת", "Network access"],
  perm_external_write: ["יצירה או שינוי בשירות אחר", "Creates or changes things in another service"],
  perm_filesystem_read: ["קריאת קבצים", "Reads files"],
  perm_filesystem_write: ["כתיבת קבצים", "Writes files"],
  perm_subprocess: ["הפעלת תוכניות אחרות", "Starts other programs"],
  perm_credentials: ["שימוש בהרשאה שמורה בשם מישהו", "Uses a stored credential on someone's behalf"],
  limits: ["גבולות", "Limits"],
  maxTimeout: ["זמן מרבי לקריאה לכלי (שניות, עד 3600)", "Longest tool call (seconds, up to 3600)"],
  maxOutput: ["פלט מרבי של כלי (תווים)", "Longest tool output (characters)"],
  limitsHint: [
    "ריק: הגבול של המערכת. אפשר רק להוריד אותו.",
    "Empty: the system's limit. These can only lower it.",
  ],
  hosts: ["לאן כלים עם גישה לרשת יכולים לפנות", "Where tools with network access may connect"],
  anyHost: ["בלי הגבלה נוספת", "No extra limit"],
  onlyTheseHosts: ["רק לכתובות ברשימה", "Only the hosts in the list"],
  hostPatterns: [
    "שורה לכל כתובת, כמו api.example.com או ‎*.example.com‎. רשימה ריקה חוסמת הכול.",
    "One per line, like api.example.com or *.example.com. An empty list blocks them all.",
  ],
  policyReset: ["ביטול המדיניות", "Remove the policy"],
  policyResetConfirm: [
    "לבטל את המדיניות? כל כלי יהיה מותר שוב.",
    "Remove the policy? Every tool will be allowed again.",
  ],
  policyNextRuns: ["השינוי חל על הרצות שמתחילות מעכשיו.", "The change applies to runs that start from now on."],
  // Audit log
  auditTitle: ["יומן פעולות", "Audit log"],
  auditSub: [
    "כל שינוי בארגון: מי, מה, מתי והאם הצליח. היומן שרשרת חתומה שאי אפשר לשנות בשקט.",
    "Every change in the organization: who, what, when and whether it worked. The log is a signed chain that can't be changed quietly.",
  ],
  actionFilter: ["פעולה, כמו member.*", "Action, like member.*"],
  outcome: ["תוצאה", "Outcome"],
  out_success: ["הצליח", "Succeeded"],
  out_denied: ["נדחה", "Refused"],
  out_failure: ["נכשל", "Failed"],
  from: ["מתאריך", "From"],
  to: ["עד תאריך", "To"],
  when: ["מתי", "When"],
  who: ["מי", "Who"],
  action: ["פעולה", "Action"],
  target: ["על מה", "On what"],
  noAudit: ["אין רשומות שמתאימות.", "No entries match."],
  system: ["המערכת", "The system"],
  details: ["פרטים", "Details"],
  address: ["כתובת", "Address"],
  browser: ["דפדפן", "Browser"],
  fingerprint: ["טביעת אצבע", "Fingerprint"],
  checkChain: ["בדיקת שלמות היומן", "Check the log is intact"],
  chainOk: [
    "היומן שלם: נבדקו {n} רשומות. טביעת האצבע של הרשומה האחרונה (‎#{seq}‎):",
    "The log is intact: {n} entries checked. The fingerprint of the last entry (#{seq}):",
  ],
  chainBad: ["היומן שונה ברשומה ‎#{seq}‎: {reason}", "The log was changed at entry #{seq}: {reason}"],
  chainHint: [
    "את טביעת האצבע שומרים מחוץ למערכת, כדי להוכיח בהמשך ששום דבר לא שונה עד אליה.",
    "Keep the fingerprint outside this system to prove later that nothing up to it was changed.",
  ],
  // Schedules (a swarm that runs by itself)
  schedules: ["תזמונים", "Schedules"],
  schedulesHint: [
    "הנחיל ירוץ בעצמו בזמנים שתבחרו, עם המשימה והמפתח שתבחרו כאן. כל ריצה מופיעה ברשימת ההרצות.",
    "The swarm runs by itself at the times you choose, with the task and key chosen here. Each run shows in the runs list.",
  ],
  noSchedules: ["לנחיל הזה אין עדיין תזמונים.", "This swarm has no schedules yet."],
  newSchedule: ["תזמון חדש", "New schedule"],
  editSchedule: ["עריכת תזמון", "Edit schedule"],
  scheduleName: ["שם התזמון", "Schedule name"],
  repeats: ["חזרה", "Repeats"],
  kind_once: ["פעם אחת", "Once"],
  kind_daily: ["כל יום", "Every day"],
  kind_weekly: ["בימים נבחרים בשבוע", "On chosen days of the week"],
  kind_monthly: ["כל חודש", "Every month"],
  kind_cron: ["ביטוי cron (מתקדם)", "Cron expression (advanced)"],
  atTime: ["שעה", "Time"],
  onDate: ["תאריך", "Date"],
  onDays: ["ימים", "Days"],
  dayOfMonth: ["יום בחודש", "Day of the month"],
  dayOfMonthHint: [
    "בחודש שאין בו את היום הזה (למשל 31 באפריל) לא תהיה ריצה.",
    "A month without this day (such as April 31) is skipped.",
  ],
  cronExpr: ["ביטוי cron", "Cron expression"],
  cronHint: [
    "חמישה שדות: דקה, שעה, יום בחודש, חודש, יום בשבוע (0 הוא יום ראשון). לדוגמה, כל חצי שעה בין 8:00 ל-18:00 בימים ראשון עד חמישי:",
    "Five fields: minute, hour, day of month, month, day of week (0 is Sunday). For example, every half hour from 8:00 to 18:00, Sunday to Thursday:",
  ],
  timeZone: ["אזור זמן", "Time zone"],
  pickDays: ["יש לבחור לפחות יום אחד.", "Pick at least one day."],
  nextRun: ["הריצה הבאה", "Next run"],
  lastRun: ["הריצה האחרונה", "Last run"],
  noMoreRuns: ["לא מתוכננות עוד ריצות", "No more runs planned"],
  paused: ["מושהה", "Paused"],
  pause: ["השהיה", "Pause"],
  resume: ["חידוש", "Resume"],
  runNow: ["הרצה עכשיו", "Run now"],
  schedMissing: [
    "התזמון חסר אצל המתזמן (Temporal), ולכן הוא לא ירוץ. אפשר ליצור אותו מחדש.",
    "The scheduler (Temporal) doesn't have this schedule, so it won't run. You can recreate it.",
  ],
  recreate: ["יצירה מחדש", "Recreate"],
  schedUnreachable: [
    "אין כרגע קשר למתזמן (Temporal), ולכן לא מוצגת הריצה הבאה.",
    "The scheduler (Temporal) can't be reached right now, so the next run isn't shown.",
  ],
  lastSkipped: ["בפעם האחרונה לא התחילה ריצה: {reason}", "Last time no run started: {reason}"],
  everyDayAt: ["כל יום ב-{time}", "Every day at {time}"],
  weeklyAt: ["בימים {days} ב-{time}", "On {days} at {time}"],
  monthlyAt: ["ב-{day} בכל חודש ב-{time}", "On day {day} of every month at {time}"],
  onceAt: ["פעם אחת, {date} ב-{time}", "Once, {date} at {time}"],
  cronAt: ["לפי cron: {cron}", "By cron: {cron}"],
  scheduled: ["מתוזמנת", "Scheduled"],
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
