// The live backend, through Vite's /api proxy (vite.config.ts picks which).

import { ApiError, type CheckoutResult, type DataSource, type MeData } from "./source";
import type {
  CalibrationCheck,
  CheckoutResponse,
  CheckoutStatusResponse,
  ConsentDetail,
  Dashboard,
  LessonSummary,
  MasteryResponse,
  ProgressResponse,
  Subscription,
  TiersResponse,
  Usage,
  WhoAmI,
} from "./types";

const TOKEN_KEY = "nevo.me.token";

export const token = {
  get(): string | null {
    try {
      return sessionStorage.getItem(TOKEN_KEY);
    } catch {
      return null;
    }
  },
  set(value: string | null) {
    try {
      if (value) sessionStorage.setItem(TOKEN_KEY, value);
      else sessionStorage.removeItem(TOKEN_KEY);
    } catch {
      /* private window: the session lasts as long as the tab's memory */
    }
  },
};

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  const bearer = token.get();
  if (bearer) headers.Authorization = `Bearer ${bearer}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  if (response.status === 204) return undefined as T;
  const json = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = json?.detail;
    throw new ApiError(response.status, typeof detail === "object" ? detail?.code : undefined, detail);
  }
  return json as T;
}

export async function signIn(email: string, password: string): Promise<void> {
  const session = await call<{ accessToken: string }>("POST", "/api/v1/auth/login/password", { email, password });
  token.set(session.accessToken);
}

export function signOut() {
  void call("POST", "/api/v1/auth/logout").catch(() => undefined);
  token.set(null);
}

export const live: DataSource = {
  mode: "live",

  async load(): Promise<MeData> {
    const who = await call<WhoAmI>("GET", "/api/v1/auth/me");
    const consentRequired = who.consent?.required ?? false;
    const [consent, dashboard, lessons, usage, subscription, tiers, mastery, progress, calibration] = await Promise.all([
      consentRequired ? call<ConsentDetail>("GET", "/api/v1/me/consent") : Promise.resolve(null),
      call<Dashboard>("GET", "/api/v1/students/me/dashboard"),
      call<LessonSummary[]>("GET", "/api/v1/lessons"),
      call<Usage>("GET", "/api/v1/me/usage"),
      call<Subscription>("GET", "/api/v1/me/subscription"),
      call<TiersResponse>("GET", "/api/v1/me/tiers"),
      call<MasteryResponse>("GET", "/api/v1/me/mastery"),
      call<ProgressResponse>("GET", "/api/v1/me/progress"),
      call<{ checks: CalibrationCheck[] }>("GET", "/api/v1/me/calibration").then((r) => r.checks),
    ]);
    return { who, consent, dashboard, lessons, usage, subscription, tiers, mastery, progress, calibration };
  },

  async resendGuardian() {
    await call("POST", "/api/v1/me/guardian-invite/resend");
  },

  async changeGuardian(email) {
    await call("POST", "/api/v1/me/guardian-invite", { contact: email });
  },

  async checkout(tier, payAgain = false): Promise<CheckoutResult> {
    try {
      const checkout = await call<CheckoutResponse>("POST", "/api/v1/me/checkout", { tier, payAgain });
      return { kind: "redirect", checkout };
    } catch (error) {
      if (error instanceof ApiError && error.code === "payment_pending") return { kind: "pending" };
      if (error instanceof ApiError && error.code === "payment_abandoned") {
        const detail = error.detail as { paymentUrl?: string } | undefined;
        return { kind: "abandoned", paymentUrl: detail?.paymentUrl };
      }
      throw error;
    }
  },

  checkoutStatus(reference) {
    return call<CheckoutStatusResponse>("GET", `/api/v1/me/checkout/${encodeURIComponent(reference)}`);
  },

  async doublePaymentSeen() {
    await call("POST", "/api/v1/me/subscription/double-payment/seen");
  },
};
