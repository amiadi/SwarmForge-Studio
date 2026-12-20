// Logos on the "connect a sign-in provider" cards (ConnectProvider.tsx),
// as single-colour paths on a 24 x 24 grid. Taken unchanged from Simple
// Icons 16.41.0 (https://simpleicons.org, icon data under CC0-1.0), with
// each brand's own colour from the same source. The names and logos are
// their owners' trademarks and are shown only to say which service a card
// connects. Providers with no logo here (Microsoft's, OpenLDAP, SAML) show
// letters instead.
import type { ProviderKey } from "./idpGuides";

export interface Logo {
  /** The brand's colour, as #rrggbb. */
  color: string;
  /** The SVG path, viewBox 0 0 24 24. */
  d: string;
}

export const LOGOS: Partial<Record<ProviderKey, Logo>> = {
  google: {
    color: "#4285F4",
    d: "M12.48 10.92v3.28h7.84c-.24 1.84-.853 3.187-1.787 4.133-1.147 1.147-2.933 2.4-6.053 2.4-4.827 0-8.6-3.893-8.6-8.72s3.773-8.72 8.6-8.72c2.6 0 4.507 1.027 5.907 2.347l2.307-2.307C18.747 1.44 16.133 0 12.48 0 5.867 0 .307 5.387.307 12s5.56 12 12.173 12c3.573 0 6.267-1.173 8.373-3.36 2.16-2.16 2.84-5.213 2.84-7.667 0-.76-.053-1.467-.173-2.053H12.48z",
  },
  okta: {
    color: "#007DC1",
    d: "M12 0C5.389 0 0 5.35 0 12s5.35 12 12 12 12-5.35 12-12S18.611 0 12 0zm0 18c-3.325 0-6-2.675-6-6s2.675-6 6-6 6 2.675 6 6-2.675 6-6 6z",
  },
  keycloak: {
    color: "#4D4D4D",
    d: "m18.742 1.182-12.493.002C4.155 4.784 2.079 8.393 0 12.002c2.071 3.612 4.162 7.214 6.252 10.816l12.49-.004 3.089-5.404h2.158v-.002H24L23.996 6.59h-2.168zM8.327 4.792h2.081l1.04 1.8-3.12 5.413 3.117 5.403-1.035 1.81H8.327a2047.566 2047.566 0 0 0-4.168-7.204C5.547 9.606 6.937 7.2 8.327 4.792Zm6.241 0 2.086.003c1.393 2.405 2.78 4.813 4.166 7.222l-4.167 7.2h-2.08c-.382-.562-1.038-1.808-1.038-1.808l3.123-5.405-3.124-5.413z",
  },
  oidc: {
    color: "#F78C40",
    d: "M14.54.889l-3.63 1.773v18.17c-4.15-.52-7.27-2.78-7.27-5.5 0-2.58 2.8-4.75 6.63-5.41v-2.31C4.42 8.322 0 11.502 0 15.332c0 3.96 4.74 7.24 10.91 7.78l3.63-1.71V.888m.64 6.724v2.31c1.43.25 2.71.7 3.76 1.31l-1.97 1.11 7.03 1.53-.5-5.21-1.87 1.06c-1.74-1.06-3.96-1.81-6.45-2.11z",
  },
};
