// Named scenarios: a /me learner in one exact state, held in memory, so any
// screen can be opened in that state on demand (harness spec §6, "Lydia
// decides design by looking"). Each one is the same wire shapes the live
// backend returns, so a scenario that renders is a response that renders.
//
// Deterministic: every scenario carries its own `now`, so "seven days before
// the anniversary" is seven days before whatever date it says, every time.
//
// Built from the axes in harness spec §3, plus the hand-written interactions
// in §4. Names are what a failure reports, so they read as the state.

import type { MeData } from "../api/source";
import type {
  CalibrationCheck,
  CheckoutStatusResponse,
  ConceptLevels,
  LessonSummary,
  RecentProgress,
  Subscription,
  TierKey,
  Usage,
} from "../api/types";

export interface Scenario {
  name: string;
  group: string;
  title: string;
  /** What the scenario proves, in a sentence. Shown in the scenario bar. */
  claim: string;
  now: string;
  data: MeData;
  /** Answers for GET /me/checkout/{reference}, for the return from Paystack. */
  checkouts?: Record<string, CheckoutStatusResponse>;
  /** Where the scenario opens. */
  path: string;
}

// ------------------------------------------------------------ building blocks

const NOW = "2027-01-20T09:00:00+01:00";
const NEXT_MONTH = "2027-01-31T23:00:00Z"; // 1 February, Lagos midnight
const days = (n: number, from = NOW) => new Date(new Date(from).getTime() + n * 86_400_000).toISOString();

const TIERS: MeData["tiers"] = {
  tiers: [
    { key: "free", lessonsPerMonth: 3, currency: "NGN" },
    { key: "monthly_12", lessonsPerMonth: 12, priceNaira: 2499, currency: "NGN" },
    { key: "monthly_25", lessonsPerMonth: 25, priceNaira: 6999, currency: "NGN" },
  ],
  purchasable: true,
  aboveTopTier: "contact",
};

const ALLOWANCE: Record<TierKey, number> = { free: 3, monthly_12: 12, monthly_25: 25 };

const usage = (tier: TierKey, used: number, resetsAt = NEXT_MONTH): Usage => ({
  tier,
  used,
  allowance: ALLOWANCE[tier],
  remaining: Math.max(0, ALLOWANCE[tier] - used),
  resetsAt,
});

const lesson = (id: string, title: string, subject: string, minutes: number, status = "completed"): LessonSummary => ({
  id,
  title,
  subject,
  status,
  segmentCount: 6,
  estimatedMinutes: minutes,
});

const LESSONS = [
  lesson("l-cells", "Cell Structure and Function", "Biology", 14),
  lesson("l-supply", "Supply and Demand", "Economics", 12),
  lesson("l-poetry", "Reading Unseen Poetry", "Literature in English", 15),
];

const progressRow = (l: LessonSummary, status: "in_progress" | "completed", position = 3): RecentProgress => ({
  lessonId: l.id,
  status,
  segmentPosition: position,
  segmentCount: l.segmentCount,
  updatedAt: days(-1),
  completedAt: status === "completed" ? days(-1) : null,
  title: l.title,
  subject: l.subject,
});

const FREE: Subscription = { tier: "free", autoRenews: false };

const concept = (id: string, name: string, levels: ConceptLevels["levels"]): ConceptLevels => {
  const order = ["knowing_and_understanding", "application", "analysis_and_evaluation"] as const;
  const reached = order.filter((l) => levels[l] === "reached");
  const top = reached[reached.length - 1];
  const next = top ? order[order.indexOf(top) + 1] : order[0];
  return { conceptId: id, conceptName: name, level: top, workingTowards: next, levels };
};

const UNLOCKED_PROGRESS = (events: MeData["progress"]["events"] = []): MeData["progress"] => ({
  locked: false,
  window: "rolling",
  since: days(-90),
  events,
});

function base(over: Partial<MeData> = {}): MeData {
  return {
    who: {
      userId: "seed-learner",
      accountType: "individual",
      role: "student",
      email: "seeded.learner@nevo.test",
      emailVerified: true,
      firstName: "Ada",
      lastName: "Kalu",
      consent: { required: false, state: "not_required" },
    },
    consent: null,
    dashboard: { student: { id: "seed-learner", firstName: "Ada", ageBand: "ss" }, recentProgress: [], onboardingComplete: true },
    lessons: [],
    usage: usage("free", 0),
    subscription: FREE,
    tiers: TIERS,
    mastery: { concepts: [] },
    progress: { locked: true, unlocksWith: "monthly_12" },
    calibration: [],
    ...over,
  };
}

const under18 = (state: "outstanding" | "dormant" | "granted", over: Partial<MeData> = {}): MeData => {
  const b = base(over);
  return {
    ...b,
    who: { ...b.who, firstName: "Tobi", lastName: "Adebayo", consent: { required: true, state } },
    dashboard: { ...b.dashboard, student: { ...b.dashboard.student, firstName: "Tobi", ageBand: "ss" } },
    consent: {
      required: true,
      state,
      guardianContact: "guardian@nevo.test",
      invitedAt: days(state === "dormant" ? -15 : -2),
      lastSentAt: days(state === "dormant" ? -15 : -2),
      dormantSince: state === "dormant" ? days(-1) : undefined,
      blocked: state === "granted" ? [] : ["upload", "checkout"],
      actions: state === "granted" ? [] : ["resend", "change_contact"],
    },
  };
};

const paid = (tier: Exclude<TierKey, "free">, endsIn: number, over: Partial<Subscription> = {}): Subscription => ({
  tier,
  periodEnd: days(endsIn),
  autoRenews: false,
  ...over,
});

const prediction = (lessonId: string, predicted: CalibrationCheck["predicted"], reached?: CalibrationCheck["reached"], gap?: string): CalibrationCheck => ({
  lessonId,
  predicted,
  predictedAt: days(-1),
  reached,
  answered: true,
  gap,
});

// ------------------------------------------------------------------ the set

const S = (s: Omit<Scenario, "now"> & { now?: string }): Scenario => ({ now: NOW, ...s });

export const SCENARIOS: Scenario[] = [
  // Account
  S({
    name: "january-learner-nothing-yet",
    group: "Account",
    title: "A new learner with no mastery data at all",
    claim: "Every learner at launch: verified, free, nothing uploaded, no evidence on any level.",
    path: "/me",
    data: base(),
  }),
  S({
    name: "under-18-guardian-waiting",
    group: "Account",
    title: "Under 18, guardian emailed, inside fourteen days",
    claim: "Inside the app with the navigation present; only uploading waits on consent.",
    path: "/me",
    data: under18("outstanding"),
  }),
  S({
    name: "under-18-guardian-past-fourteen-days",
    group: "Account",
    title: "Under 18, guardian never answered, past fourteen days",
    claim: "The fourteen-day message replaces the body; the actions do not change.",
    path: "/me",
    data: under18("dormant"),
  }),
  S({
    name: "under-18-guardian-consented",
    group: "Account",
    title: "Under 18, guardian consented",
    claim: "No waiting card; uploading is open.",
    path: "/me/lessons",
    data: under18("granted", { lessons: LESSONS, usage: usage("free", 1) }),
  }),

  // Allowance and tier
  S({
    name: "free-partly-used",
    group: "Allowance",
    title: "Free, two of three used",
    claim: "Ready lessons lead Home; uploading is open with one left.",
    path: "/me",
    data: base({ lessons: LESSONS, usage: usage("free", 2) }),
  }),
  S({
    name: "free-exhausted",
    group: "Allowance",
    title: "Free, all three used",
    claim: "The lower-tier refusal names Standard and routes to the tiers.",
    path: "/me/lessons",
    data: base({ lessons: LESSONS, usage: usage("free", 3) }),
  }),
  S({
    name: "free-day-before-reset",
    group: "Allowance",
    title: "Free, exhausted, the day before the calendar month resets",
    claim: "The reset date is 1 February in Lagos, not a countdown.",
    now: "2027-01-31T09:00:00+01:00",
    path: "/me/lessons",
    data: base({ lessons: LESSONS, usage: usage("free", 3) }),
  }),
  S({
    name: "standard-exhausted",
    group: "Allowance",
    title: "Standard, all twelve used",
    claim: "The refusal names Full, and the reset is the purchase anniversary.",
    path: "/me/lessons",
    data: base({
      lessons: LESSONS,
      usage: usage("monthly_12", 12, days(9)),
      subscription: paid("monthly_12", 9),
      progress: UNLOCKED_PROGRESS(),
    }),
  }),
  S({
    name: "full-exhausted-asks-for-more",
    group: "Allowance",
    title: "Full, all twenty five used",
    claim: "Nothing above 25 is sold; the route is a conversation.",
    path: "/me/lessons",
    data: base({
      lessons: LESSONS,
      usage: usage("monthly_25", 25, days(12)),
      subscription: paid("monthly_25", 12),
      progress: { ...UNLOCKED_PROGRESS(), window: "full" },
    }),
  }),

  // Payment
  S({
    name: "payment-confirming",
    group: "Payment",
    title: "A payment still being confirmed",
    claim: "The buy prompt is replaced in its own footprint; nothing offers a second payment.",
    path: "/me/plan",
    data: base({ lessons: LESSONS, usage: usage("free", 2), subscription: { ...FREE, pendingPayment: { reference: "seed-ref-pending", tier: "monthly_12" } } }),
  }),
  S({
    name: "return-from-paystack-confirming",
    group: "Payment",
    title: "Back from Paystack, money sent, not confirmed",
    claim: "55's confirming state, one action, no payment.",
    path: "/me/billing/complete?reference=seed-ref-pending",
    data: base({ subscription: { ...FREE, pendingPayment: { reference: "seed-ref-pending", tier: "monthly_12" } } }),
    checkouts: { "seed-ref-pending": { reference: "seed-ref-pending", tier: "monthly_12", status: "pending" } },
  }),
  S({
    name: "return-from-paystack-abandoned",
    group: "Payment",
    title: "Back from Paystack without paying",
    claim: "Abandoned is not failed: nothing taken, one Start again.",
    path: "/me/billing/complete?reference=seed-ref-abandoned",
    data: base(),
    checkouts: {
      "seed-ref-abandoned": { reference: "seed-ref-abandoned", tier: "monthly_12", status: "abandoned", paymentUrl: "https://checkout.paystack.com/seed" },
    },
  }),
  S({
    name: "return-from-paystack-failed",
    group: "Payment",
    title: "A payment that genuinely failed",
    claim: "Never red; both ways forward present.",
    path: "/me/billing/complete?reference=seed-ref-failed",
    data: base(),
    checkouts: { "seed-ref-failed": { reference: "seed-ref-failed", tier: "monthly_12", status: "failed" } },
  }),
  S({
    name: "return-from-paystack-paid",
    group: "Payment",
    title: "A payment confirmed",
    claim: "Your month has started. No celebration.",
    path: "/me/billing/complete?reference=seed-ref-paid",
    data: base({ subscription: paid("monthly_12", 31), usage: usage("monthly_12", 0, days(31)), progress: UNLOCKED_PROGRESS() }),
    checkouts: { "seed-ref-paid": { reference: "seed-ref-paid", tier: "monthly_12", status: "success", periodEnd: days(31) } },
  }),
  S({
    name: "paid-twice-through-abandoned-page",
    group: "Payment",
    title: "Paid twice through the abandoned page",
    claim: "Both months are granted and the learner is told.",
    path: "/me/plan",
    data: base({
      usage: usage("monthly_12", 1, days(31)),
      subscription: paid("monthly_12", 62, {
        doublePayment: { references: ["seed-ref-a", "seed-ref-b"], tier: "monthly_12", periodEnd: days(62) },
      }),
      progress: UNLOCKED_PROGRESS(),
    }),
  }),

  // Renewal
  S({
    name: "standard-running",
    group: "Renewal",
    title: "Standard, a month running",
    claim: "Plan and end date as data; no auto-renew toggle.",
    path: "/me/plan",
    data: base({ lessons: LESSONS, usage: usage("monthly_12", 7, days(29)), subscription: paid("monthly_12", 29), progress: UNLOCKED_PROGRESS() }),
  }),
  S({
    name: "renewal-first-reminder-due",
    group: "Renewal",
    title: "Seven days before the month ends",
    claim: "The first reminder has gone; the screen does not change tone.",
    path: "/me/plan",
    data: base({
      lessons: LESSONS,
      usage: usage("monthly_12", 9, days(7)),
      subscription: paid("monthly_12", 7, { renewalReminderSentAt: days(0) }),
      progress: UNLOCKED_PROGRESS(),
    }),
  }),
  S({
    name: "lapsed-to-free",
    group: "Renewal",
    title: "A month that has ended",
    claim: "The same card; lessons stay openable and progress goes behind the lock.",
    path: "/me/plan",
    data: base({ lessons: LESSONS, usage: usage("free", 2), subscription: { ...FREE, endedAt: "2027-01-18T08:00:00Z" } }),
  }),

  // Home and material
  S({
    name: "lesson-waiting-part-way",
    group: "Material",
    title: "A lesson stepped away from part way",
    claim: "It leads Home as waiting for them, not as a debt.",
    path: "/me",
    data: base({ lessons: LESSONS, usage: usage("free", 3), dashboard: { ...base().dashboard, recentProgress: [progressRow(LESSONS[0], "in_progress")] } }),
  }),
  S({
    name: "finished-everything",
    group: "Material",
    title: "Every lesson finished",
    claim: "One quiet caught-up line; nothing counted.",
    path: "/me",
    data: base({ lessons: LESSONS, usage: usage("free", 3), dashboard: { ...base().dashboard, recentProgress: LESSONS.map((l) => progressRow(l, "completed", 6)) } }),
  }),
  S({
    name: "upload-parsing-and-not-prepared",
    group: "Material",
    title: "One lesson preparing, one that could not be prepared",
    claim: "A lesson Nevo could not prepare says so in the approved line.",
    path: "/me/lessons",
    data: base({
      usage: usage("free", 2),
      lessons: [lesson("l-new", "Organic Chemistry Notes", "Chemistry", 0, "processing"), lesson("l-bad", "Scanned Handout", "Chemistry", 0, "failed"), ...LESSONS.slice(0, 1)],
    }),
  }),

  // Mastery
  S({
    name: "progress-locked-on-free",
    group: "Mastery",
    title: "Progress on the free tier",
    claim: "A locked 200, never a fault; no score, no bar.",
    path: "/me/progress",
    data: base({ lessons: LESSONS, mastery: { concepts: [concept("c-cell", "Cell organelles", { knowing_and_understanding: "reached" })] } }),
  }),
  S({
    name: "mastery-absent-on-every-level",
    group: "Mastery",
    title: "Concepts worked on, nothing observed at any level",
    claim: "Absent and not are different facts and are drawn differently.",
    path: "/me/progress",
    data: base({
      subscription: paid("monthly_12", 20),
      usage: usage("monthly_12", 2, days(20)),
      progress: UNLOCKED_PROGRESS(),
      mastery: { concepts: [concept("c-cell", "Cell organelles", {}), concept("c-supply", "The law of demand", {})] },
    }),
  }),
  S({
    name: "mastery-every-state",
    group: "Mastery",
    title: "Each level at reached, working, not and absent",
    claim: "Four states per level, independently, with no number anywhere.",
    path: "/me/progress",
    data: base({
      subscription: paid("monthly_12", 20),
      usage: usage("monthly_12", 5, days(20)),
      progress: UNLOCKED_PROGRESS([
        { conceptId: "c-cell", conceptName: "Cell organelles", level: "application", reachedAt: days(-3) },
        { conceptId: "c-cell", conceptName: "Cell organelles", level: "knowing_and_understanding", reachedAt: days(-12) },
      ]),
      mastery: {
        concepts: [
          concept("c-cell", "Cell organelles", { knowing_and_understanding: "reached", application: "reached", analysis_and_evaluation: "working" }),
          concept("c-supply", "The law of demand", { knowing_and_understanding: "reached", application: "not" }),
          concept("c-meter", "Iambic metre", { knowing_and_understanding: "working" }),
          concept("c-osmo", "Osmosis", { knowing_and_understanding: "not", application: "not", analysis_and_evaluation: "not" }),
        ],
      },
    }),
  }),

  // Calibration
  S({
    name: "calibration-after-lesson",
    group: "Calibration",
    title: "Recalibrated off the lessons just finished",
    claim: "Matched, over and under read with equal weight; no figure.",
    path: "/me/calibration",
    data: base({
      lessons: LESSONS,
      calibration: [
        prediction("l-cells", "application", "application", "matched"),
        prediction("l-supply", "analysis_and_evaluation", "application", "over_by_one"),
        prediction("l-poetry", "knowing_and_understanding", "application", "under_by_one"),
        prediction("l-poetry", "application", undefined, undefined),
      ],
    }),
  }),

  // Interactions (harness spec §4), written by hand
  S({
    name: "exhausted-while-payment-confirming",
    group: "Interactions",
    title: "Allowance exhausted while a payment is confirming",
    claim: "Not invited to buy what they already bought, and can still open what they have.",
    path: "/me/lessons",
    data: base({ lessons: LESSONS, usage: usage("free", 3), subscription: { ...FREE, pendingPayment: { reference: "seed-ref-pending", tier: "monthly_12" } } }),
  }),
  S({
    name: "confirming-while-renewal-due",
    group: "Interactions",
    title: "A payment confirming while a renewal reminder is due",
    claim: "The pending card takes the buy prompt's place; no second payment.",
    path: "/me/plan",
    data: base({
      lessons: LESSONS,
      usage: usage("monthly_12", 10, days(6)),
      subscription: paid("monthly_12", 6, { renewalReminderSentAt: days(-1), pendingPayment: { reference: "seed-ref-renew", tier: "monthly_12" } }),
      progress: UNLOCKED_PROGRESS(),
    }),
  }),
];

export const scenarioByName = (name: string | null | undefined): Scenario | undefined =>
  SCENARIOS.find((s) => s.name === name);
