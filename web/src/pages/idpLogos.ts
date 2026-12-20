// Logos on the "connect a sign-in provider" cards and panel titles
// (ConnectProvider.tsx). The files in src/assets/idp-logos come from the
// project's owner (December 2026), cleaned for a small square tile: the
// empty margins cut, a flattened checker background made transparent (AD
// FS), the words left out where the logo has a symbol of its own
// (Keycloak, Active Directory, OpenID Connect, SAML), 128 x 128 PNG. The
// names and logos are their owners' trademarks and are shown only to say
// which service a card connects.
import ad from "../assets/idp-logos/ad.png";
import adfs from "../assets/idp-logos/adfs.png";
import entra from "../assets/idp-logos/entra.png";
import google from "../assets/idp-logos/google.png";
import keycloak from "../assets/idp-logos/keycloak.png";
import oidc from "../assets/idp-logos/oidc.png";
import okta from "../assets/idp-logos/okta.png";
import openldap from "../assets/idp-logos/openldap.png";
import saml from "../assets/idp-logos/saml.png";
import type { ProviderKey } from "./idpGuides";

export const LOGOS: Record<ProviderKey, string> = { entra, google, okta, keycloak, adfs, ad, openldap, oidc, saml };
