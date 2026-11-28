// One interface, two implementations: the live backend, and a named scenario
// held in memory. Screens never know which they are reading.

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
  TierKey,
  TiersResponse,
  Usage,
  WhoAmI,
} from "./types";

export interface MeData {
  who: WhoAmI;
  consent: ConsentDetail | null;
  dashboard: Dashboard;
  lessons: LessonSummary[];
  usage: Usage;
  subscription: Subscription;
  tiers: TiersResponse;
  mastery: MasteryResponse;
  progress: ProgressResponse;
  calibration: CalibrationCheck[];
}

export type CheckoutResult =
  | { kind: "redirect"; checkout: CheckoutResponse }
  | { kind: "pending" }
  | { kind: "abandoned"; paymentUrl?: string };

export interface DataSource {
  readonly mode: "live" | "scenario";
  load(): Promise<MeData>;
  resendGuardian(): Promise<void>;
  changeGuardian(email: string): Promise<void>;
  checkout(tier: Exclude<TierKey, "free">, payAgain?: boolean): Promise<CheckoutResult>;
  checkoutStatus(reference: string): Promise<CheckoutStatusResponse>;
  doublePaymentSeen(): Promise<void>;
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string | undefined,
    readonly detail: unknown,
  ) {
    super(code ?? `HTTP ${status}`);
  }
}
