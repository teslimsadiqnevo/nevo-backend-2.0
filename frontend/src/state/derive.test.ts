import { describe, expect, it } from "vitest";
import { copy } from "../copy";
import { SCENARIOS } from "../scenarios";
import { calibrationLine, homeState, levelCells, uploadGate } from "./derive";

const data = (name: string) => SCENARIOS.find((s) => s.name === name)!.data;

describe("uploadGate", () => {
  it("asks for consent before anything else", () => {
    const d = data("under-18-guardian-waiting");
    expect(uploadGate(d.who, d.consent, { ...d.usage, remaining: 0 }, d.subscription, d.tiers).kind).toBe("consent");
  });

  it("puts a pending payment ahead of the upgrade", () => {
    const d = data("exhausted-while-payment-confirming");
    expect(uploadGate(d.who, d.consent, d.usage, d.subscription, d.tiers).kind).toBe("pending");
  });

  it("names the next tier up from Standard as Full", () => {
    const d = data("standard-exhausted");
    const gate = uploadGate(d.who, d.consent, d.usage, d.subscription, d.tiers);
    expect(gate).toMatchObject({ kind: "upgrade", next: "monthly_25", nextLessons: 25 });
  });

  it("routes the top tier to a conversation", () => {
    const d = data("full-exhausted-asks-for-more");
    expect(uploadGate(d.who, d.consent, d.usage, d.subscription, d.tiers).kind).toBe("contact");
  });
});

describe("levelCells", () => {
  it("draws a missing level as absent, never as not", () => {
    const cells = levelCells({ conceptId: "c", conceptName: "c", levels: { application: "not" } });
    expect(cells.map((c) => c.state)).toEqual(["absent", "not", "absent"]);
  });
});

describe("homeState", () => {
  it("a lesson stepped away from leads, with the ready ones still below", () => {
    const d = data("lesson-waiting-part-way");
    const state = homeState(d.dashboard, d.lessons);
    expect(state.kind).toBe("inprogress");
    if (state.kind === "inprogress") expect(state.ready.map((l) => l.id)).toEqual(["l-supply", "l-poetry"]);
  });
});

describe("calibrationLine", () => {
  it("reads over as expected-more and under as reached-more", () => {
    const base = { lessonId: "l", predictedAt: "", answered: true } as const;
    expect(calibrationLine({ ...base, predicted: "analysis_and_evaluation", reached: "application", gap: "over_by_one" })).toBe("over");
    expect(calibrationLine({ ...base, predicted: "knowing_and_understanding", reached: "application", gap: "under_by_one" })).toBe("under");
    expect(calibrationLine({ ...base, predicted: "application", answered: false })).toBeNull();
  });
});

describe("copy", () => {
  it("has no em dash anywhere (house voice)", () => {
    const strings: string[] = [];
    const walk = (v: unknown) => {
      if (typeof v === "string") strings.push(v);
      else if (typeof v === "function") strings.push(String((v as (...a: unknown[]) => unknown)("X", "1 March", "monthly_12", 12)));
      else if (v && typeof v === "object") Object.values(v).forEach(walk);
    };
    walk(copy);
    expect(strings.filter((s) => s.includes("—"))).toEqual([]);
  });
});

describe("scenario names", () => {
  it("are unique, so a failure names one scenario", () => {
    const names = SCENARIOS.map((s) => s.name);
    expect(new Set(names).size).toBe(names.length);
  });
});
