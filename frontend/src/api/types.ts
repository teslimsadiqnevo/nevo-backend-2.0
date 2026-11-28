// The /me wire shapes, copied from the backend's response models so a
// scenario fixture and a live response are the same type. Source files are
// named on each block; if one of them changes, this file changes with it.

export type Iso = string;

// src/nevo/api/individual_auth.py: WhoAmI, ConsentState
export type ConsentStateName = "not_required" | "outstanding" | "granted" | "dormant";

export interface WhoAmI {
  userId: string;
  accountType: "school" | "individual";
  role: string;
  email?: string;
  emailVerified: boolean;
  firstName?: string;
  lastName?: string;
  consent?: { required: boolean; state: ConsentStateName };
}

// src/nevo/api/guardian_consent.py: ConsentResponse
export interface ConsentDetail {
  required: boolean;
  state: ConsentStateName;
  guardianContact?: string;
  invitedAt?: Iso;
  lastSentAt?: Iso;
  dormantSince?: Iso;
  blocked: string[];
  actions: string[];
}

// src/nevo/api/me_usage.py: UsageResponse
export type TierKey = "free" | "monthly_12" | "monthly_25";

export interface Usage {
  tier: TierKey;
  used: number;
  allowance: number;
  remaining: number;
  resetsAt: Iso;
}

// src/nevo/api/me_billing.py
export interface Tier {
  key: TierKey;
  lessonsPerMonth: number;
  priceNaira?: number;
  currency: "NGN";
}

export interface TiersResponse {
  tiers: Tier[];
  purchasable: boolean;
  aboveTopTier: "contact";
}

export type CheckoutStatus = "pending" | "abandoned" | "success" | "failed";

export interface CheckoutStatusResponse {
  reference: string;
  tier: TierKey;
  status: CheckoutStatus;
  periodEnd?: Iso;
  paymentUrl?: string;
  paidTwice?: boolean;
}

export interface CheckoutResponse {
  authorizationUrl: string;
  reference: string;
}

export interface Subscription {
  tier: TierKey;
  periodEnd?: Iso;
  renewalReminderSentAt?: Iso;
  /** On free after a paid month ran out: when the last one ended. Omitted otherwise. */
  endedAt?: Iso;
  autoRenews: false;
  pendingPayment?: { reference: string; tier: TierKey };
  doublePayment?: { references: string[]; tier: TierKey; periodEnd?: Iso };
}

// src/nevo/api/me_mastery.py
export type Level = "knowing_and_understanding" | "application" | "analysis_and_evaluation";
export type LevelState = "reached" | "working" | "not";

export interface ConceptLevels {
  conceptId: string;
  conceptName: string;
  level?: Level;
  workingTowards?: Level;
  /** One entry per level something was observed at. No entry is absent, not `not`. */
  levels: Partial<Record<Level, LevelState>>;
}

export interface MasteryResponse {
  concepts: ConceptLevels[];
}

export interface ProgressResponse {
  locked: boolean;
  unlocksWith?: string;
  window?: "rolling" | "full";
  since?: Iso;
  events?: { conceptId: string; conceptName: string; level: Level; reachedAt: Iso }[];
}

// src/nevo/api/me_calibration.py
export type Gap = "matched" | "over" | "under" | string;

export interface CalibrationCheck {
  lessonId: string;
  predicted: Level;
  predictedAt: Iso;
  reached?: Level;
  answered: boolean;
  gap?: Gap;
}

// src/nevo/api/product_learning.py: student_dashboard (individual: no assignments)
export interface RecentProgress {
  lessonId: string;
  status: string;
  segmentPosition: number;
  updatedAt: Iso;
  completedAt?: Iso | null;
  title: string;
  subject?: string | null;
  segmentCount: number;
}

export interface Dashboard {
  student: { id: string; firstName?: string; ageBand?: string };
  recentProgress: RecentProgress[];
  onboardingComplete: boolean;
}

// src/nevo/api/response_models.py: LessonSummaryResponse (the fields /me reads)
export interface LessonSummary {
  id: string;
  title: string;
  status: string;
  subject?: string | null;
  segmentCount: number;
  estimatedMinutes: number;
}
