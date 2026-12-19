// The optional outside check on the sign-up page: Cloudflare Turnstile
// or Google reCAPTCHA (v2), only when the system admin turned one on
// (GET /v1/signup's `captcha`). The server verifies the token
// (app/api/signup_guard.py) and allows the provider's script and frame
// in the page's Content-Security-Policy (app/api/routers/web.py).
import { useEffect, useRef } from "react";
import type { SignupCaptcha } from "../lib/types";

interface Widget {
  render: (element: HTMLElement, options: Record<string, unknown>) => unknown;
  reset?: (id?: unknown) => void;
}

declare global {
  interface Window {
    turnstile?: Widget;
    grecaptcha?: Widget & { ready?: (cb: () => void) => void };
  }
}

const SCRIPTS: Record<SignupCaptcha["provider"], string> = {
  turnstile: "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit",
  recaptcha: "https://www.google.com/recaptcha/api.js?render=explicit",
};

function load(src: string): Promise<void> {
  const existing = document.querySelector(`script[src="${src}"]`);
  if (existing) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = src;
    script.async = true;
    script.onload = () => resolve();
    script.onerror = () => reject(new Error("the check couldn't load"));
    document.head.appendChild(script);
  });
}

function widget(provider: SignupCaptcha["provider"]): Promise<Widget | undefined> {
  if (provider === "turnstile") return Promise.resolve(window.turnstile);
  const g = window.grecaptcha;
  if (!g?.ready) return Promise.resolve(g);
  return new Promise((resolve) => g.ready?.(() => resolve(window.grecaptcha)));
}

/** Renders the check and reports its token (null when it expires or
 * fails, so the form can't be sent with a stale one). */
export function Captcha({
  captcha,
  onToken,
  onError,
}: {
  captcha: SignupCaptcha;
  onToken: (token: string | null) => void;
  onError: (message: string) => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    let gone = false;
    load(SCRIPTS[captcha.provider])
      .then(() => widget(captcha.provider))
      .then((w) => {
        if (gone || !box.current) return;
        if (!w) throw new Error("the check couldn't load");
        w.render(box.current, {
          sitekey: captcha.site_key,
          callback: (token: string) => onToken(token),
          "expired-callback": () => onToken(null),
          "error-callback": () => onToken(null),
        });
      })
      .catch((error: Error) => {
        if (!gone) onError(error.message);
      });
    return () => {
      gone = true;
    };
    // The site key and provider don't change while the page is open.
  }, [captcha.provider, captcha.site_key]);
  return <div className="captcha" ref={box} />;
}
