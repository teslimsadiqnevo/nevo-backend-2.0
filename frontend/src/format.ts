import type { Level, TierKey } from "./api/types";

// Lydia's tier names (54 Tiers). The keys are neutral identifiers.
const TIER_NAMES: Record<TierKey, string> = {
  free: "Free",
  monthly_12: "Standard",
  monthly_25: "Full",
};

export const tierName = (key: TierKey): string => TIER_NAMES[key] ?? key;

// The S21 names a learner reads (commit 58f31a6). The engine's own words
// (knowledge, analysis) never reach a /me surface.
const LEVEL_NAMES: Record<Level, string> = {
  knowing_and_understanding: "Knowing and understanding",
  application: "Application",
  analysis_and_evaluation: "Analysis and evaluation",
};

export const LEVELS: Level[] = ["knowing_and_understanding", "application", "analysis_and_evaluation"];

export const levelName = (level: Level): string => LEVEL_NAMES[level] ?? level;

// Every date a learner reads is a Lagos date, because every month boundary
// the backend draws is a Lagos boundary. "1 March", never a time.
export const longDate = (iso: string): string =>
  new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long", timeZone: "Africa/Lagos" }).format(
    new Date(iso),
  );

export const naira = (n: number): string => `₦${n.toLocaleString("en-NG")}`;

export const initials = (first?: string, last?: string): string =>
  [first, last ? `${last[0]}.` : ""].filter(Boolean).join(" ");
