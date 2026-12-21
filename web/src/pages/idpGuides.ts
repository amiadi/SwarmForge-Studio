// What an org admin needs to connect each kind of sign-in provider: the
// exact steps at the provider, the few values to bring back, and how those
// values become the body SwarmForge sends to /v1/org/identity/providers/*.
// Each text is [Hebrew, English]; **bold** marks what to click or pick, and
// {name} is filled in with the step's values. Read by ConnectProvider.tsx.

export type Text = readonly [string, string];
export type ProviderKey = "entra" | "google" | "okta" | "keycloak" | "adfs" | "ad" | "openldap" | "oidc" | "saml";
export type Protocol = "oidc" | "saml" | "ldap";

/** What the steps can show: the redirect address of this installation, and
 * what the admin typed so far (so a step can show their own domain). */
export interface GuideContext {
  callback: string;
  values: Record<string, string>;
}

export interface Step {
  text: Text;
  /** A value to copy as is (a redirect address, a script). */
  copy?: (ctx: GuideContext) => string;
  /** Show the copy value as a block of code (a script), not one line. */
  block?: boolean;
  link?: { href: (ctx: GuideContext) => string; label: Text };
}

export interface FieldSpec {
  key: string;
  label: Text;
  hint?: Text;
  placeholder?: string;
  secret?: boolean;
  /** Left to right (addresses, ids). */
  ltr?: boolean;
  optional?: boolean;
  multiline?: boolean;
  initial?: string;
}

export interface Guide {
  key: ProviderKey;
  name: string;
  protocol: Protocol;
  /** One line on the card. */
  blurb: Text;
  /** What the admin will need, said before the steps. */
  needs: Text;
  /** A quicker way: a script to run at the provider (Entra ID, AD). */
  quick?: { title: Text; steps: Step[]; paste?: { label: Text; hint: Text } };
  steps: Step[];
  /** Steps that need what the provider got once it's connected (SAML). */
  after?: Step[];
  /** null: the full form of that protocol (the "other" cards). */
  fields: FieldSpec[] | null;
}

const NAME: FieldSpec = {
  key: "name",
  label: ["השם בדף הכניסה", "Name on the sign-in page"],
  hint: ["כך יופיע הכפתור לאנשי הארגון.", "What the button says for your people."],
};
const CLIENT_SECRET: FieldSpec = { key: "client_secret", label: ["Client secret", "Client secret"], secret: true, ltr: true };

export const GUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** A single-quoted shell word, whatever the text. */
export function shellWord(text: string): string {
  return `'${text.replace(/'/g, `'\\''`)}'`;
}

// Microsoft Graph and the delegated permissions a sign-in needs: openid,
// profile, email and User.Read (Microsoft's fixed ids for them).
const GRAPH = "00000003-0000-0000-c000-000000000000";
const GRAPH_SCOPES = [
  "37f7f235-527c-4136-accd-4a02d197296e",
  "14dad69e-099b-42c9-810b-d002981feec1",
  "64a6cdd6-aab1-4aaf-94b8-3cc8405e90d0",
  "e1fe6dd8-ba31-4d61-89e7-88639da4683d",
];

/** A Bash script for Azure Cloud Shell that registers the app the way the
 * manual steps do, then prints its tenant, client id and secret as JSON
 * for the admin to paste back. */
export function entraScript(appName: string, callback: string): string {
  const access = JSON.stringify([
    { resourceAppId: GRAPH, resourceAccess: GRAPH_SCOPES.map((id) => ({ id, type: "Scope" })) },
  ]);
  const claims = JSON.stringify({ idToken: [{ name: "email", essential: false }] });
  return [
    "# SwarmForge sign-in: registers the app in your Entra ID (Azure Cloud Shell, Bash).",
    `APP_NAME=${shellWord(appName || "SwarmForge")}`,
    `REDIRECT=${shellWord(callback)}`,
    'APP_ID=$(az ad app create --display-name "$APP_NAME" --sign-in-audience AzureADMyOrg \\',
    '  --web-redirect-uris "$REDIRECT" \\',
    `  --optional-claims ${shellWord(claims)} \\`,
    `  --required-resource-accesses ${shellWord(access)} \\`,
    "  --query appId -o tsv)",
    'if [ -n "$APP_ID" ]; then',
    '  az ad sp create --id "$APP_ID" > /dev/null',
    "  sleep 20",
    '  az ad app permission admin-consent --id "$APP_ID" \\',
    '    || echo "Grant admin consent later: App registrations > $APP_NAME > API permissions."',
    '  az ad app credential reset --id "$APP_ID" --display-name swarmforge --years 1 -o json',
    "fi",
  ].join("\n");
}

/** The tenant, client id and secret from the script's output (or any text
 * holding its JSON), or null. */
export function parseEntraOutput(text: string): { tenant_id: string; client_id: string; client_secret: string } | null {
  const pick = (key: string) => text.match(new RegExp(`"${key}"\\s*:\\s*"([^"]+)"`))?.[1] ?? "";
  const tenant = pick("tenant");
  const appId = pick("appId");
  const password = pick("password");
  if (!GUID.test(tenant) || !GUID.test(appId) || !password) return null;
  return { tenant_id: tenant.toLowerCase(), client_id: appId, client_secret: password };
}

/** What's wrong with the Entra ID values, as [field, message] pairs. The
 * server checks the same (app/admin/org_identity.py normalize_oidc). */
export function entraProblems(v: Record<string, string>): [string, Text][] {
  const out: [string, Text][] = [];
  const tenant = (v.tenant_id ?? "").trim();
  const client = (v.client_id ?? "").trim();
  const secret = (v.client_secret ?? "").trim();
  if (tenant && !GUID.test(tenant)) {
    out.push(["tenant_id", ["זה צריך להיות ה-Directory (tenant) ID: מזהה בצורת GUID מעמוד ה-Overview של האפליקציה, לא שם דומיין.", "This is the Directory (tenant) ID: a GUID from the app's Overview page, not a domain name."]]);
  }
  if (client && !GUID.test(client)) {
    out.push(["client_id", ["זה צריך להיות ה-Application (client) ID: מזהה בצורת GUID מאותו עמוד.", "This is the Application (client) ID: a GUID from the same page."]]);
  } else if (client && tenant && client.toLowerCase() === tenant.toLowerCase()) {
    out.push(["client_id", ["זה ה-Tenant ID. ה-Client ID הוא השורה Application (client) ID באותו עמוד.", "That's the tenant ID. The client ID is the Application (client) ID line on the same page."]]);
  }
  if (secret && GUID.test(secret)) {
    out.push(["client_secret", ["נראה שזה ה-Secret ID. צריך את ה-Value, שמוצג רק פעם אחת כשיוצרים את הסוד.", "This looks like the Secret ID. Copy the Value instead; it's shown once, when the secret is made."]]);
  }
  return out;
}

const REDIRECT_STEP = (text: Text): Step => ({ text, copy: (c) => c.callback });

export const GUIDES: Guide[] = [
  {
    key: "entra",
    name: "Microsoft Entra ID",
    protocol: "oidc",
    blurb: ["Microsoft 365 ו-Azure. מומלץ לרוב הארגונים.", "Microsoft 365 and Azure. Right for most organizations."],
    needs: [
      "צריך שלושה ערכים מ-Entra ID: Directory (tenant) ID, Application (client) ID והערך (Value) של סוד. ה-Tenant ID נועל את הכניסה לארגון שלכם בלבד. בערך חמש דקות, עם הרשאה לרשום אפליקציות.",
      "You'll bring back three values from Entra ID: the Directory (tenant) ID, the Application (client) ID and a client secret's Value. The tenant ID keeps sign-in to your own organization. About five minutes, with a role that may register apps.",
    ],
    quick: {
      title: ["הדרך המהירה: סקריפט ב-Azure Cloud Shell", "The quick way: a script in Azure Cloud Shell"],
      steps: [
        {
          text: ["פתחו את **Azure Cloud Shell** (Bash), מחוברים כמנהל של Entra ID.", "Open **Azure Cloud Shell** (Bash), signed in as an Entra ID admin."],
          link: { href: () => "https://shell.azure.com/bash", label: ["פתיחת Cloud Shell", "Open Cloud Shell"] },
        },
        {
          text: [
            "העתיקו והדביקו את הסקריפט. הוא רושם את האפליקציה עם כתובת החזרה, טענת ה-email, ההרשאות והסכמת המנהל, ויוצר סוד לשנה.",
            "Copy and paste the script. It registers the app with the redirect address, the email claim, the permissions and admin consent, and makes a secret for one year.",
          ],
          copy: (c) => entraScript(c.values.app_name ?? "SwarmForge", c.callback),
          block: true,
        },
      ],
      paste: {
        label: ["הדביקו כאן את מה שהסקריפט הדפיס", "Paste what the script printed"],
        hint: ["השדות למטה יתמלאו לבד.", "The fields below fill in by themselves."],
      },
    },
    steps: [
      {
        text: [
          "ב-**Microsoft Entra admin center**: **App registrations** ← **New registration**. שם: {app_name}. **Supported account types**: ‏**Single tenant** (רק הארגון שלכם).",
          "In the **Microsoft Entra admin center**: **App registrations** → **New registration**. Name: {app_name}. **Supported account types**: **Single tenant** (only your organization).",
        ],
        link: {
          href: () => "https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade",
          label: ["פתיחת App registrations", "Open App registrations"],
        },
      },
      REDIRECT_STEP([
        "**Redirect URI**: בחרו **Web** והדביקו את הכתובת הזו. אחר כך **Register**.",
        "**Redirect URI**: pick **Web** and paste this address. Then **Register**.",
      ]),
      {
        text: [
          "בעמוד **Overview** העתיקו למטה את **Application (client) ID** ואת **Directory (tenant) ID**. אלה שני מזהים שונים.",
          "On the **Overview** page, copy the **Application (client) ID** and the **Directory (tenant) ID** below. They're two different ids.",
        ],
      },
      {
        text: [
          "**Certificates & secrets** ← **New client secret**. העתיקו את העמודה **Value** (לא Secret ID). היא מוצגת פעם אחת בלבד. רשמו לעצמכם את תאריך התפוגה.",
          "**Certificates & secrets** → **New client secret**. Copy the **Value** column (not the Secret ID); it's shown only once. Note when it expires.",
        ],
      },
      {
        text: [
          "**Token configuration** ← **Add optional claim** ← **ID** ← סמנו **email** ← **Add**, ואשרו את הרשאת ה-email של Microsoft Graph.",
          "**Token configuration** → **Add optional claim** → **ID** → tick **email** → **Add**, and accept the Microsoft Graph email permission.",
        ],
      },
      {
        text: [
          "**API permissions**: ודאו ש-**openid**, **profile**, **email** ו-**User.Read** של Microsoft Graph ברשימה, ולחצו **Grant admin consent**.",
          "**API permissions**: make sure Microsoft Graph's **openid**, **profile**, **email** and **User.Read** are listed, and press **Grant admin consent**.",
        ],
      },
    ],
    fields: [
      { ...NAME, initial: "Microsoft" },
      {
        key: "app_name",
        label: ["שם האפליקציה ב-Entra ID", "Application name in Entra ID"],
        hint: ["השם שיופיע לאנשים במסך ההסכמה של Microsoft.", "What people see on Microsoft's consent screen."],
        initial: "SwarmForge",
      },
      { key: "tenant_id", label: ["Directory (tenant) ID", "Directory (tenant) ID"], ltr: true, placeholder: "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" },
      { key: "client_id", label: ["Application (client) ID", "Application (client) ID"], ltr: true, placeholder: "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" },
      { ...CLIENT_SECRET, label: ["Client secret (Value)", "Client secret (Value)"] },
    ],
  },
  {
    key: "google",
    name: "Google Workspace",
    protocol: "oidc",
    blurb: ["חשבונות Google של הארגון.", "Your organization's Google accounts."],
    needs: [
      "צריך Client ID ו-Client secret מ-Google Cloud, בפרויקט של הארגון. הגדרת המשתמשים כ-Internal היא מה שמשאיר בחוץ חשבונות Google שאינם של הארגון.",
      "You'll bring back a Client ID and a Client secret from Google Cloud, in a project of your organization. Setting the audience to Internal is what keeps out Google accounts that aren't yours.",
    ],
    steps: [
      {
        text: [
          "ב-**Google Auth Platform** ‏(Google Cloud console): ‏**Audience** ← **User type**: ‏**Internal**. אם זה פרויקט חדש, מלאו קודם **Branding** (שם ודוא\"ל תמיכה).",
          "In **Google Auth Platform** (Google Cloud console): **Audience** → **User type**: **Internal**. In a new project, fill in **Branding** first (a name and a support email).",
        ],
        link: { href: () => "https://console.cloud.google.com/auth/audience", label: ["פתיחת Audience", "Open Audience"] },
      },
      {
        text: ["**Clients** ← **Create client** ← **Application type**: ‏**Web application**.", "**Clients** → **Create client** → **Application type**: **Web application**."],
        link: { href: () => "https://console.cloud.google.com/auth/clients/create", label: ["יצירת Client", "Create a client"] },
      },
      REDIRECT_STEP([
        "**Authorized redirect URIs** ← **Add URI**, הדביקו את הכתובת הזו ו-**Create**.",
        "**Authorized redirect URIs** → **Add URI**, paste this address, then **Create**.",
      ]),
      { text: ["העתיקו למטה את **Client ID** ואת **Client secret**.", "Copy the **Client ID** and the **Client secret** below."] },
    ],
    fields: [
      { ...NAME, initial: "Google" },
      { key: "client_id", label: ["Client ID", "Client ID"], ltr: true, placeholder: "1234-abc.apps.googleusercontent.com" },
      CLIENT_SECRET,
    ],
  },
  {
    key: "okta",
    name: "Okta",
    protocol: "oidc",
    blurb: ["אפליקציית OIDC ב-Okta.", "An OIDC app in Okta."],
    needs: [
      "צריך את כתובת ה-Okta של הארגון, Client ID ו-Client secret.",
      "You'll bring back your Okta domain, a Client ID and a Client secret.",
    ],
    steps: [
      {
        text: [
          "ב-**Okta Admin Console**: ‏**Applications** ← **Create App Integration** ← **OIDC - OpenID Connect** ← **Web Application**.",
          "In the **Okta Admin Console**: **Applications** → **Create App Integration** → **OIDC - OpenID Connect** → **Web Application**.",
        ],
      },
      REDIRECT_STEP([
        "**Sign-in redirect URIs**: הדביקו את הכתובת הזו. **Grant type**: ‏**Authorization Code**.",
        "**Sign-in redirect URIs**: paste this address. **Grant type**: **Authorization Code**.",
      ]),
      {
        text: [
          "**Assignments**: בחרו מי מהארגון ייכנס (כולם או קבוצות), ו-**Save**.",
          "**Assignments**: pick who may sign in (everyone or groups), then **Save**.",
        ],
      },
      {
        text: [
          "העתיקו למטה את **Client ID**, את **Client secret** ואת כתובת ה-Okta (למשל acme.okta.com, בלי -admin).",
          "Copy the **Client ID**, the **Client secret** and your Okta domain (such as acme.okta.com, without -admin) below.",
        ],
      },
    ],
    fields: [
      { ...NAME, initial: "Okta" },
      { key: "domain", label: ["כתובת Okta", "Okta domain"], ltr: true, placeholder: "acme.okta.com" },
      { key: "client_id", label: ["Client ID", "Client ID"], ltr: true },
      CLIENT_SECRET,
    ],
  },
  {
    key: "keycloak",
    name: "Keycloak",
    protocol: "oidc",
    blurb: ["Realm ב-Keycloak (גם Red Hat build).", "A Keycloak realm (Red Hat build too)."],
    needs: ["צריך את כתובת השרת, שם ה-realm, Client ID ו-Client secret.", "You'll bring back the server address, the realm, a Client ID and a Client secret."],
    steps: [
      {
        text: [
          "ב-Admin Console של Keycloak, ב-realm של הארגון: ‏**Clients** ← **Create client** ← **OpenID Connect**, ‏Client ID למשל swarmforge.",
          "In Keycloak's Admin Console, in your organization's realm: **Clients** → **Create client** → **OpenID Connect**, with a Client ID such as swarmforge.",
        ],
      },
      { text: ["**Client authentication**: פועל. **Standard flow**: פועל.", "**Client authentication**: on. **Standard flow**: on."] },
      REDIRECT_STEP(["**Valid redirect URIs**: הדביקו את הכתובת הזו ו-**Save**.", "**Valid redirect URIs**: paste this address, then **Save**."]),
      { text: ["בלשונית **Credentials** העתיקו את **Client secret** למטה.", "On the **Credentials** tab, copy the **Client secret** below."] },
    ],
    fields: [
      { ...NAME, initial: "Keycloak" },
      { key: "server", label: ["כתובת השרת", "Server address"], ltr: true, placeholder: "https://sso.acme.com" },
      { key: "realm", label: ["Realm", "Realm"], ltr: true, placeholder: "acme" },
      { key: "client_id", label: ["Client ID", "Client ID"], ltr: true, initial: "swarmforge" },
      CLIENT_SECRET,
    ],
  },
  {
    key: "adfs",
    name: "AD FS",
    protocol: "saml",
    blurb: ["Active Directory Federation Services, ב-SAML.", "Active Directory Federation Services, over SAML."],
    needs: [
      "צריך רק את כתובת שרת ה-AD FS. אחרי החיבור מוסיפים אצל AD FS ‏Relying Party Trust, בסקריפט PowerShell אחד.",
      "You only need the AD FS server's address. Once connected, you add a relying party trust in AD FS, with one PowerShell script.",
    ],
    steps: [
      {
        text: [
          "כתבו למטה את כתובת שרת ה-AD FS (למשל adfs.acme.com). המטא-דאטה נקרא מ-/FederationMetadata/2007-06/FederationMetadata.xml.",
          "Type the AD FS server's address below (such as adfs.acme.com). Its metadata is read from /FederationMetadata/2007-06/FederationMetadata.xml.",
        ],
      },
    ],
    after: [
      {
        text: [
          "על שרת ה-AD FS, ב-PowerShell כמנהל, הריצו את זה. הוא מוסיף את SwarmForge כ-Relying Party Trust מהמטא-דאטה שלו, מתיר לכולם להיכנס (אפשר לצמצם לקבוצה אחר כך), ושולח דוא\"ל, שם ומזהה קבוע.",
          "On the AD FS server, in PowerShell as an admin, run this. It adds SwarmForge as a relying party trust from its metadata, lets everyone sign in (you can narrow it to a group later), and sends the email, name and a persistent id.",
        ],
        copy: (c) => adfsScript(c.values.sp_metadata ?? ""),
        block: true,
      },
      {
        text: [
          "אם AD FS לא סומך על התעודה של שרת הכניסה (CA פנימי), הורידו את המטא-דאטה מהכתובת הזו לקובץ, והחליפו ב-MetadataUrl את MetadataFile.",
          "If AD FS doesn't trust the sign-in service's certificate (an internal CA), save the metadata from this address to a file and use -MetadataFile instead of -MetadataUrl.",
        ],
        copy: (c) => c.values.sp_metadata ?? "",
      },
    ],
    fields: [
      { ...NAME, initial: "AD FS" },
      { key: "host", label: ["כתובת שרת ה-AD FS", "AD FS server address"], ltr: true, placeholder: "adfs.acme.com" },
    ],
  },
  {
    key: "ad",
    name: "Active Directory",
    protocol: "ldap",
    blurb: ["כניסה בשם וסיסמה של הדומיין, דרך LDAPS.", "Domain user name and password, over LDAPS."],
    needs: [
      "צריך את שם הדומיין, חשבון שירות רגיל (לא מנהל) והסיסמה שלו. שרת הכניסה צריך להגיע לבקרי הדומיין בפורט 636.",
      "You'll need the domain's name, an ordinary service account (never an admin) and its password. The sign-in service must reach the domain controllers on port 636.",
    ],
    quick: {
      title: ["חשבון השירות, ב-PowerShell", "The service account, in PowerShell"],
      steps: [
        {
          text: [
            "על מחשב עם RSAT, כמנהל דומיין, צרו חשבון קריאה בלבד. הסקריפט שואל על סיסמה.",
            "On a machine with RSAT, as a domain admin, make a read-only account. The script asks for a password.",
          ],
          copy: (c) => adServiceAccountScript(c.values.domain ?? ""),
          block: true,
        },
      ],
    },
    steps: [
      {
        text: [
          "כתבו את שם הדומיין (למשל acme.local). השרת ו-Base DN מתמלאים לבד, ואפשר לשנות.",
          "Type the domain's name (such as acme.local). The server and the base DN fill in by themselves; change them if needed.",
        ],
      },
      {
        text: [
          "אם התעודה של בקרי הדומיין מ-CA פנימי, ייצאו את תעודת ה-root CA בפורמט Base-64 (.cer) והדביקו אותה למטה.",
          "If the domain controllers' certificate comes from an internal CA, export the root CA certificate as Base-64 (.cer) and paste it below.",
        ],
      },
    ],
    fields: [
      { ...NAME, initial: "Active Directory" },
      { key: "domain", label: ["שם הדומיין", "Domain name"], ltr: true, placeholder: "acme.local" },
      { key: "servers", label: ["שרתים", "Servers"], ltr: true, multiline: true, hint: ["שורה לכל שרת, עד חמישה.", "One per line, up to five."] },
      { key: "base_dn", label: ["Base DN", "Base DN"], ltr: true },
      { key: "bind_dn", label: ["חשבון השירות", "Service account"], ltr: true, placeholder: "svc-swarmforge@acme.local" },
      { key: "bind_password", label: ["סיסמת חשבון השירות", "Service account password"], ltr: true, secret: true },
      { key: "root_ca_pem", label: ["תעודת root CA (רשות)", "Root CA certificate (optional)"], ltr: true, multiline: true, optional: true, placeholder: "-----BEGIN CERTIFICATE-----" },
    ],
  },
  {
    key: "openldap",
    name: "OpenLDAP",
    protocol: "ldap",
    blurb: ["OpenLDAP ושרתי LDAP דומים.", "OpenLDAP and similar LDAP servers."],
    needs: [
      "צריך כתובת שרת, Base DN וחשבון לחיפוש (bind DN) עם סיסמה. השדות מוכנים ל-inetOrgPerson עם uid.",
      "You'll need a server address, a base DN and an account to search with (bind DN) and its password. The attributes are set for inetOrgPerson with uid.",
    ],
    steps: [
      {
        text: [
          "השתמשו בחשבון שיכול רק לקרוא משתמשים (למשל cn=swarmforge,ou=services,dc=acme,dc=com). עדיף ldaps://.",
          "Use an account that can only read people (such as cn=swarmforge,ou=services,dc=acme,dc=com). Prefer ldaps://.",
        ],
      },
    ],
    fields: [
      { ...NAME, initial: "OpenLDAP" },
      { key: "servers", label: ["שרתים", "Servers"], ltr: true, multiline: true, placeholder: "ldaps://ldap.acme.com:636" },
      { key: "base_dn", label: ["Base DN", "Base DN"], ltr: true, placeholder: "ou=people,dc=acme,dc=com" },
      { key: "bind_dn", label: ["Bind DN", "Bind DN"], ltr: true },
      { key: "bind_password", label: ["סיסמה", "Password"], ltr: true, secret: true },
      { key: "root_ca_pem", label: ["תעודת root CA (רשות)", "Root CA certificate (optional)"], ltr: true, multiline: true, optional: true },
    ],
  },
  {
    key: "oidc",
    name: "OpenID Connect",
    protocol: "oidc",
    blurb: ["כל ספק OIDC אחר: Auth0, PingFederate, OneLogin ועוד.", "Any other OIDC provider: Auth0, PingFederate, OneLogin and more."],
    needs: ["צריך את כתובת ה-Issuer, Client ID ו-Client secret.", "You'll bring back the issuer address, a Client ID and a Client secret."],
    steps: [
      {
        text: [
          "רשמו אצל הספק לקוח **confidential** (עם סוד), בזרימת **Authorization code**, עם scopes ‏openid profile email.",
          "Register a **confidential** client (with a secret) at the provider, with the **authorization code** flow and the scopes openid profile email.",
        ],
      },
      REDIRECT_STEP(["כתובת החזרה (Redirect URI):", "Redirect URI:"]),
      {
        text: [
          "Issuer: הכתובת לפני /.well-known/openid-configuration. אם הדבקתם את כל הכתובת, נתקן אותה.",
          "Issuer: the address before /.well-known/openid-configuration. If you paste the whole address, it's fixed for you.",
        ],
      },
    ],
    fields: null,
  },
  {
    key: "saml",
    name: "SAML 2.0",
    protocol: "saml",
    blurb: ["Entra ID, Okta, Google, OneLogin ועוד, ב-SAML.", "Entra ID, Okta, Google, OneLogin and more, over SAML."],
    needs: [
      "צריך את כתובת המטא-דאטה של הספק (או את הקובץ). אחרי החיבור רושמים אצל הספק שתי כתובות שנציג.",
      "You need the provider's metadata address (or file). Once connected, you register two addresses we show at the provider.",
    ],
    steps: [
      {
        text: [
          "איפה המטא-דאטה: Entra ID ‏(Enterprise app ← Single sign-on ← **App Federation Metadata Url**), ‏Okta (‏Sign On ← **Metadata URL**), ‏Google Workspace (‏Apps ← Custom SAML app ← **Download metadata**, קובץ).",
          "Where the metadata is: Entra ID (Enterprise app → Single sign-on → **App Federation Metadata Url**), Okta (Sign On → **Metadata URL**), Google Workspace (Apps → Custom SAML app → **Download metadata**, a file).",
        ],
      },
    ],
    after: [
      {
        text: [
          "אצל הספק: **Entity ID** (‏Identifier) הוא הכתובת הזו:",
          "At the provider, the **Entity ID** (Identifier) is this address:",
        ],
        copy: (c) => c.values.sp_entity_id ?? "",
      },
      {
        text: ["ו-**ACS** (‏Reply URL) הוא הכתובת הזו:", "and the **ACS** (Reply URL) is this one:"],
        copy: (c) => c.values.sp_acs_url ?? "",
      },
      {
        text: [
          "שלחו מהספק את הדוא\"ל והשם של האדם כמאפיינים, ו-NameID קבוע (persistent).",
          "Have the provider send the person's email and name as attributes, and a persistent NameID.",
        ],
      },
    ],
    fields: null,
  },
];

export function guideFor(key: ProviderKey): Guide {
  const found = GUIDES.find((g) => g.key === key);
  if (!found) throw new Error(`no guide for ${key}`);
  return found;
}

/** The well-known provider an OIDC issuer belongs to (as the server's
 * oidc_preset), for showing a provider's own name. */
export function presetName(preset: unknown): string | null {
  const names: Record<string, string> = {
    entra: "Microsoft Entra ID",
    google: "Google Workspace",
    okta: "Okta",
    keycloak: "Keycloak",
    adfs: "AD FS",
  };
  return typeof preset === "string" ? (names[preset] ?? null) : null;
}

export function adfsScript(spMetadata: string): string {
  const rules = [
    '@RuleTemplate = "LdapClaims"',
    '@RuleName = "Email, name and UPN"',
    'c:[Type == "http://schemas.microsoft.com/ws/2008/06/identity/claims/windowsaccountname", Issuer == "AD AUTHORITY"]',
    ' => issue(store = "Active Directory", types = ("http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress", "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name", "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/upn"), query = ";mail,displayName,userPrincipalName;{0}", param = c.Value);',
    "",
    '@RuleTemplate = "MapClaims"',
    '@RuleName = "Persistent NameID"',
    'c:[Type == "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/upn"]',
    ' => issue(Type = "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/nameidentifier", Issuer = c.Issuer, OriginalIssuer = c.OriginalIssuer, Value = c.Value, ValueType = c.ValueType, Properties["http://schemas.xmlsoap.org/ws/2005/05/identity/claimproperties/format"] = "urn:oasis:names:tc:SAML:2.0:nameid-format:persistent");',
  ].join("\n");
  return [
    "# SwarmForge sign-in: adds the relying party trust (AD FS server, PowerShell as admin).",
    "$rules = @'",
    rules,
    "'@",
    "Add-AdfsRelyingPartyTrust -Name 'SwarmForge' `",
    `  -MetadataUrl '${spMetadata.replace(/'/g, "''")}' \``,
    "  -AccessControlPolicyName 'Permit everyone' `",
    "  -IssuanceTransformRules $rules",
  ].join("\n");
}

export function adServiceAccountScript(domain: string): string {
  const upn = `svc-swarmforge@${domain || "<domain>"}`;
  return [
    "# SwarmForge sign-in: a read-only account to search the directory.",
    "New-ADUser -Name 'svc-swarmforge' `",
    `  -UserPrincipalName '${upn.replace(/'/g, "''")}' \``,
    "  -Description 'SwarmForge sign-in (LDAP read)' `",
    "  -AccountPassword (Read-Host -AsSecureString 'Password') `",
    "  -Enabled $true -PasswordNeverExpires $true -CannotChangePassword $true",
  ].join("\n");
}

/** A domain name (acme.local) as a base DN (DC=acme,DC=local). */
export function domainToBaseDn(domain: string): string {
  return domain
    .trim()
    .replace(/\.$/, "")
    .split(".")
    .filter(Boolean)
    .map((part) => `DC=${part}`)
    .join(",");
}

function host(text: string): string {
  return text
    .trim()
    .replace(/^https?:\/\//i, "")
    .replace(/\/.*$/, "")
    .toLowerCase();
}

/** Where a guided form is sent, and what. */
export function toRequest(
  key: ProviderKey,
  v: Record<string, string>,
): { path: string; body: Record<string, unknown> } {
  const trim = (k: string) => (v[k] ?? "").trim();
  const autoCreate = v.auto_create_users !== "false";
  const oidc = (issuer: string, extra: Record<string, unknown> = {}) => ({
    path: "/v1/org/identity/providers/oidc",
    body: {
      name: trim("name"),
      issuer,
      client_id: trim("client_id"),
      client_secret: v.client_secret ?? "",
      scopes: ["openid", "profile", "email"],
      id_token_mapping: false,
      auto_create_users: autoCreate,
      ...extra,
    },
  });
  const ldap = (extra: Record<string, unknown>) => ({
    path: "/v1/org/identity/providers/ldap",
    body: {
      name: trim("name"),
      servers: trim("servers")
        .split(/[\n,]/)
        .map((s) => s.trim())
        .filter(Boolean),
      start_tls: false,
      base_dn: trim("base_dn"),
      bind_dn: trim("bind_dn"),
      bind_password: v.bind_password ?? "",
      root_ca_pem: trim("root_ca_pem") || null,
      auto_create_users: autoCreate,
      ...extra,
    },
  });
  switch (key) {
    case "entra":
      return oidc(`https://login.microsoftonline.com/${trim("tenant_id").toLowerCase()}/v2.0`, { id_token_mapping: true });
    case "google":
      return oidc("https://accounts.google.com");
    case "okta":
      return oidc(`https://${host(trim("domain")).replace(/-admin\./, ".")}`);
    case "keycloak": {
      const server = trim("server").replace(/\/+$/, "").replace(/\/realms\/.*$/, "");
      const base = /^https?:\/\//i.test(server) ? server : `https://${server}`;
      return oidc(`${base}/realms/${encodeURIComponent(trim("realm"))}`);
    }
    case "adfs":
      return {
        path: "/v1/org/identity/providers/saml",
        body: {
          name: trim("name"),
          metadata_url: `https://${host(trim("host"))}/FederationMetadata/2007-06/FederationMetadata.xml`,
          binding: "redirect",
          signed_requests: false,
          name_id_format: "persistent",
          auto_create_users: autoCreate,
        },
      };
    case "ad":
      return ldap({ user_filters: ["sAMAccountName", "userPrincipalName", "mail"] });
    case "openldap":
      return ldap({
        user_object_classes: ["inetOrgPerson"],
        user_filters: ["uid", "mail"],
        id_attribute: "entryUUID",
        first_name_attribute: "givenName",
        last_name_attribute: "sn",
        display_name_attribute: "cn",
        email_attribute: "mail",
        username_attribute: "uid",
      });
    default:
      throw new Error(`${key} uses the full form`);
  }
}

/** What a failed sign-in's message most likely means, for the hints under
 * it. Entra's AADSTS codes first, then what any provider says. */
export function failureHint(text: string): Text | null {
  const hints: [RegExp, Text][] = [
    [
      /holds bytes|unsupported Unicode escape|22P05/i,
      ["אחד המאפיינים של האדם הזה מכיל בתים ולא טקסט (כמו objectGUID). הוסיפו את הספריה מחדש עם sAMAccountName כמזהה.", "One of this person's attributes holds bytes, not text (such as objectGUID). Add the directory again with sAMAccountName as the id."],
    ],
    [
      /AADSTS50011|redirect_uri|redirect uri|reply url/i,
      ["כתובת החזרה לא רשומה אצל הספק. העתיקו אותה שוב מהמדריך, בדיוק כפי שהיא.", "The redirect address isn't registered at the provider. Copy it again from the guide, exactly as it is."],
    ],
    [
      /AADSTS7000215|AADSTS7000222|invalid_client|client secret|client_secret/i,
      ["הספק לא קיבל את הסוד. ב-Entra ID צריך את ה-Value ולא את ה-Secret ID, ובדקו שהוא לא פג. מחקו את הספק וחברו שוב עם סוד חדש.", "The provider refused the secret. In Entra ID it's the Value, not the Secret ID; check that it hasn't expired. Remove the provider and connect again with a new secret."],
    ],
    [
      /AADSTS700016|AADSTS90002|unauthorized_client|application with identifier|not found in the directory/i,
      ["הספק לא מכיר את ה-Client ID בארגון הזה. בדקו שה-Client ID וה-Tenant ID מאותה אפליקציה.", "The provider doesn't know this client ID in this tenant. Check that the client ID and tenant ID come from the same app."],
    ],
    [
      /AADSTS65001|AADSTS90094|consent/i,
      ["חסרה הסכמת מנהל. ב-API permissions לחצו Grant admin consent.", "Admin consent is missing. In API permissions, press Grant admin consent."],
    ],
    [
      /AADSTS50020|AADSTS50034|AADSTS50105|AADSTS500011/i,
      ["החשבון שנכנסתם בו לא שייך לארגון, או שאין לו גישה לאפליקציה.", "The account you signed in with isn't in the organization, or isn't assigned to the app."],
    ],
    [
      /issuer|discovery|well-known|404/i,
      ["כתובת ה-Issuer לא נכונה. מחקו את הספק וחברו שוב דרך המדריך.", "The issuer address is wrong. Remove the provider and connect again through the guide."],
    ],
  ];
  return hints.find(([re]) => re.test(text))?.[1] ?? null;
}

/** The text in the given language, with {name} filled in. */
export function say(lang: "he" | "en", text: Text, vars: Record<string, string> = {}): string {
  return text[lang === "he" ? 0 : 1].replace(/\{(\w+)\}/g, (_, name: string) => vars[name] ?? `{${name}}`);
}
