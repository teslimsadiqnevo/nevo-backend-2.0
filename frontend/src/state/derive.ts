// What each surface decides to show, as pure functions over the wire data.
// The screens only draw what these return, so a test can assert the decision
// (the thing Lydia's rulings are about) without reading pixels.

import type {
  CalibrationCheck,
  ConceptLevels,
  ConsentDetail,
  Dashboard,
  Level,
  LessonSummary,
  Subscription,
  TierKey,
  TiersResponse,
  Usage,
  WhoAmI,
} from "../api/types";
import { LEVELS } from "../format";

// ---------------------------------------------------------------- Home (19)

export type HomeState =
  | { kind: "never" }
  | { kind: "outstanding"; ready: LessonSummary[] }
  | { kind: "inprogress"; waiting: { lessonId: string; title: string; subject?: string | null }; ready: LessonSummary[] }
  | { kind: "finished" };

const READY = new Set(["completed", "completed_with_review"]);

export function homeState(dashboard: Dashboard, lessons: LessonSummary[]): HomeState {
  const done = new Set(dashboard.recentProgress.filter((p) => p.status === "completed").map((p) => p.lessonId));
  const started = new Set(dashboard.recentProgress.map((p) => p.lessonId));
  const ready = lessons.filter((l) => READY.has(l.status) && !started.has(l.id));
  // The most recent lesson stepped away from leads the screen (19 C).
  const waiting = dashboard.recentProgress.find((p) => p.status !== "completed");
  if (waiting) {
    return { kind: "inprogress", waiting: { lessonId: waiting.lessonId, title: waiting.title, subject: waiting.subject }, ready };
  }
  if (ready.length) return { kind: "outstanding", ready };
  const anyTaught = lessons.some((l) => READY.has(l.status)) || done.size > 0;
  return anyTaught ? { kind: "finished" } : { kind: "never" };
}

// ------------------------------------------------- Guardian waiting (52/53)

export type GuardianNotice = { kind: "none" } | { kind: "waiting"; email: string } | { kind: "fourteen"; email: string };

export function guardianNotice(who: WhoAmI, consent: ConsentDetail | null): GuardianNotice {
  const state = consent?.state ?? who.consent?.state ?? "not_required";
  const email = consent?.guardianContact ?? "";
  if (state === "outstanding") return { kind: "waiting", email };
  if (state === "dormant") return { kind: "fourteen", email };
  return { kind: "none" };
}

// ------------------------------------------------------ Upload gate (57)

export type UploadGate =
  | { kind: "open"; remaining: number }
  | { kind: "consent"; email: string }
  // A payment in flight replaces the upgrade prompt (Lydia, 26 Nov): a learner
  // whose money has left the bank is never invited to buy again.
  | { kind: "pending" }
  | { kind: "upgrade"; used: number; resetsAt: string; next: TierKey; nextLessons: number }
  | { kind: "contact"; resetsAt: string };

export function uploadGate(
  who: WhoAmI,
  consent: ConsentDetail | null,
  usage: Usage,
  subscription: Subscription,
  tiers: TiersResponse,
): UploadGate {
  // Consent is asked first, as nevo.me.usage.require_upload_allowed does.
  const state = consent?.state ?? who.consent?.state;
  if (state === "outstanding" || state === "dormant") {
    return { kind: "consent", email: consent?.guardianContact ?? "" };
  }
  if (usage.remaining > 0) return { kind: "open", remaining: usage.remaining };
  if (subscription.pendingPayment) return { kind: "pending" };
  const bigger = tiers.tiers
    .filter((t) => t.lessonsPerMonth > usage.allowance)
    .sort((a, b) => a.lessonsPerMonth - b.lessonsPerMonth)[0];
  if (!bigger) return { kind: "contact", resetsAt: usage.resetsAt };
  return { kind: "upgrade", used: usage.used, resetsAt: usage.resetsAt, next: bigger.key, nextLessons: bigger.lessonsPerMonth };
}

// ------------------------------------------------- Your Nevo month (56)

export type MonthCard = {
  tier: TierKey;
  /** The date on the card: "Ends on" while running, "Ended on" once lapsed. */
  date?: { label: "ends" | "ended"; at: string };
  running: boolean;
  lapsed: boolean;
  /** What sits under the card: the buy prompt, or the pending card in its place. */
  prompt: "buy" | "pending";
  doublePayment?: Subscription["doublePayment"];
};

export function monthCard(subscription: Subscription, now: Date): MonthCard {
  const running = !!subscription.periodEnd && new Date(subscription.periodEnd) > now && subscription.tier !== "free";
  // A lapse is told by endedAt, never guessed: a learner who never paid has
  // no endedAt, and is not told their month ended.
  const lapsed = !running && !!subscription.endedAt;
  const date = running
    ? { label: "ends" as const, at: subscription.periodEnd! }
    : lapsed
      ? { label: "ended" as const, at: subscription.endedAt! }
      : undefined;
  return {
    tier: subscription.tier,
    date,
    running,
    lapsed,
    prompt: subscription.pendingPayment ? "pending" : "buy",
    doublePayment: subscription.doublePayment,
  };
}

// ------------------------------------------------------ Checkout (55)

export type CheckoutEntry = { kind: "choose" } | { kind: "already" };

/** Whether the tiers page may offer a payment at all. */
export function checkoutEntry(subscription: Subscription): CheckoutEntry {
  return subscription.pendingPayment ? { kind: "already" } : { kind: "choose" };
}

// ------------------------------------------------------ Mastery (22)

/**
 * A level is drawn in one of four ways, and absent is not `not`: absent means
 * nothing was observed at that level, `not` means it was observed and not
 * reached. The screens must never draw them alike (harness spec §4).
 */
export type LevelCell = { level: Level; state: "reached" | "working" | "not" | "absent" };

export function levelCells(concept: ConceptLevels): LevelCell[] {
  return LEVELS.map((level) => ({ level, state: concept.levels[level] ?? "absent" }));
}

export function hasAnyMastery(concepts: ConceptLevels[]): boolean {
  return concepts.some((c) => Object.keys(c.levels).length > 0);
}

// ------------------------------------------------------ Calibration (58)

export type CalibrationLine = "matched" | "over" | "under" | "none";

export function calibrationLine(check: CalibrationCheck): CalibrationLine | null {
  if (!check.answered) return null;
  if (!check.reached || !check.gap) return "none";
  if (check.gap === "matched") return "matched";
  // over: expected more than reached. under: reached more than expected.
  return check.gap.startsWith("over") ? "over" : "under";
}
