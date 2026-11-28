// Every named scenario, opened in the real app at its own path. A failure
// names the scenario, not a line number (harness spec §6).

import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { copy } from "../copy";
import { SCENARIOS, type Scenario } from "./index";

const open = async (s: Scenario) => {
  const sep = s.path.includes("?") ? "&" : "?";
  window.history.pushState({}, "", `${s.path}${sep}scenario=${s.name}`);
  render(<App />);
  // the scenario source resolves on the next tick
  await act(async () => {
    await Promise.resolve();
  });
};

const named = (name: string) => {
  const s = SCENARIOS.find((x) => x.name === name);
  if (!s) throw new Error(`no scenario ${name}`);
  return s;
};

beforeEach(() => {
  sessionStorage.clear();
  vi.spyOn(globalThis, "fetch").mockImplementation(() => {
    throw new Error("a scenario reached the network");
  });
});
afterEach(() => {
  vi.restoreAllMocks();
  document.body.innerHTML = "";
});

describe("every scenario opens", () => {
  it.each(SCENARIOS.map((s) => [s.name, s] as const))("%s", async (_name, s) => {
    await open(s);
    expect(document.querySelector(".main")).not.toBeNull();
    // Nothing seeded reaches the network.
    expect(globalThis.fetch).not.toHaveBeenCalled();
    // No score, percentage or grade on any learner surface.
    expect(document.querySelector(".main")!.textContent).not.toMatch(/\d+\s?%/);
  });
});

describe("states and the rulings behind them", () => {
  it("january-learner-nothing-yet: the first-time line, not the caught-up one", async () => {
    await open(named("january-learner-nothing-yet"));
    expect(screen.getByTestId("home-never")).toHaveTextContent(copy.home.never);
    expect(screen.queryByTestId("home-finished")).toBeNull();
  });

  it("under-18-guardian-waiting: inside the app, the waiting body", async () => {
    await open(named("under-18-guardian-waiting"));
    const card = screen.getByTestId("guardian-waiting");
    expect(card).toHaveTextContent(copy.guardian.waiting("guardian@nevo.test"));
    expect(within(card).getByText(copy.guardian.sendAgain)).toBeInTheDocument();
    expect(screen.getAllByText(copy.nav.lessons).length).toBeGreaterThan(0);
  });

  it("under-18-guardian-past-fourteen-days: the words change, the actions do not", async () => {
    await open(named("under-18-guardian-past-fourteen-days"));
    const card = screen.getByTestId("guardian-fourteen");
    expect(card).toHaveTextContent(copy.guardian.fourteen);
    expect(within(card).getByText(copy.guardian.sendAgain)).toBeInTheDocument();
    expect(within(card).getByText(copy.guardian.differentEmail)).toBeInTheDocument();
  });

  it("free-exhausted: the lower-tier refusal names Standard", async () => {
    await open(named("free-exhausted"));
    expect(screen.getByText(/You have used all 3 of your lessons/)).toHaveTextContent("Standard gives you 12 lessons a month");
    expect(screen.getByText(copy.limits.seeTiers)).toBeInTheDocument();
  });

  it("free-day-before-reset: the reset is 1 February, Lagos", async () => {
    await open(named("free-day-before-reset"));
    expect(screen.getByText(/They reset on 1 February\./)).toBeInTheDocument();
  });

  it("full-exhausted-asks-for-more: a conversation, never a fourth price", async () => {
    await open(named("full-exhausted-asks-for-more"));
    expect(screen.getByText(/You have used all 25/)).toBeInTheDocument();
    expect(screen.getByText(copy.limits.getInTouch)).toBeInTheDocument();
    expect(screen.queryByText(copy.limits.seeTiers)).toBeNull();
  });

  it("payment-confirming: the pending card replaces the buy prompt", async () => {
    await open(named("payment-confirming"));
    expect(screen.getByTestId("month-pending")).toHaveTextContent(copy.month.pendingBody);
    expect(screen.queryByText(copy.month.buyAnother)).toBeNull();
  });

  it("return-from-paystack-abandoned: not failed, nothing taken, one Start again", async () => {
    await open(named("return-from-paystack-abandoned"));
    const state = await screen.findByTestId("return-abandoned");
    expect(state).toHaveTextContent(copy.checkout.abandonedBody);
    expect(screen.queryByText(copy.checkout.failed)).toBeNull();
    expect(within(state).getAllByRole("button")).toHaveLength(1);
  });

  it("return-from-paystack-failed: both ways forward", async () => {
    await open(named("return-from-paystack-failed"));
    await screen.findByTestId("return-failed");
    expect(screen.getByText(copy.checkout.tryAgain)).toBeInTheDocument();
    expect(screen.getByText(copy.checkout.differentMethod)).toBeInTheDocument();
  });

  it("return-from-paystack-confirming: one action and it carries no payment", async () => {
    await open(named("return-from-paystack-confirming"));
    const state = await screen.findByTestId("return-confirming");
    expect(within(state).getByText(copy.checkout.backToLessons)).toBeInTheDocument();
    expect(within(state).queryByText(/Pay|Start again|Try again/)).toBeNull();
  });

  it("paid-twice-through-abandoned-page: the learner is told, with both months", async () => {
    await open(named("paid-twice-through-abandoned-page"));
    const told = screen.getByTestId("double-payment");
    // 62 days on from 20 January is 23 March: both months are in the date.
    expect(told).toHaveTextContent("23 March");
  });

  it("standard-running: no auto-renew toggle, the running line", async () => {
    await open(named("standard-running"));
    expect(screen.getByTestId("month-running")).toBeInTheDocument();
    expect(screen.getByText(/Nothing renews on its own\. Buy another month before/)).toBeInTheDocument();
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("lapsed-to-free: Ended on, the date, and the lapsed line", async () => {
    await open(named("lapsed-to-free"));
    const card = screen.getByTestId("month-lapsed");
    expect(card).toHaveTextContent("Ended on");
    expect(card).toHaveTextContent("18 January");
    expect(screen.getByText(copy.month.lapsed("18 January"))).toBeInTheDocument();
    expect(screen.getByText(copy.month.buyAnother)).toBeInTheDocument();
  });

  it("january-learner-nothing-yet: never paid is not told a month ended", async () => {
    window.history.pushState({}, "", "/me/plan?scenario=january-learner-nothing-yet");
    render(<App />);
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByTestId("month-free")).not.toHaveTextContent("Ended on");
  });

  it("lesson-waiting-part-way: waiting for them, not owed", async () => {
    await open(named("lesson-waiting-part-way"));
    expect(screen.getByTestId("home-inprogress")).toHaveTextContent(copy.home.waitingLine);
  });

  it("finished-everything: one quiet line, nothing counted", async () => {
    await open(named("finished-everything"));
    expect(screen.getByTestId("home-finished")).toHaveTextContent(copy.home.finished);
  });

  it("upload-parsing-and-not-prepared: the approved could-not-prepare line", async () => {
    await open(named("upload-parsing-and-not-prepared"));
    expect(screen.getByTestId("lesson-failed")).toHaveTextContent(copy.lessons.couldNotPrepare);
    expect(screen.getByTestId("lesson-preparing")).toBeInTheDocument();
  });

  it("progress-locked-on-free: the locked panel, not a fault", async () => {
    await open(named("progress-locked-on-free"));
    expect(screen.getByTestId("progress-locked")).toHaveTextContent(copy.limits.progressLocked);
  });

  it("mastery-absent-on-every-level: every level absent, none drawn as not", async () => {
    await open(named("mastery-absent-on-every-level"));
    for (const head of screen.getAllByRole("button", { expanded: false })) fireEvent.click(head);
    const cells = [...document.querySelectorAll("[data-state]")];
    expect(cells.length).toBe(6);
    expect(cells.every((c) => c.getAttribute("data-state") === "absent")).toBe(true);
  });

  it("mastery-every-state: reached, working, not and absent are four different drawings", async () => {
    await open(named("mastery-every-state"));
    for (const head of screen.getAllByRole("button", { expanded: false })) fireEvent.click(head);
    const classes = (state: string) =>
      [...document.querySelectorAll(`[data-state="${state}"]`)].map((c) => c.className).filter((v, i, a) => a.indexOf(v) === i);
    const drawn = ["reached", "working", "not", "absent"].map((s) => classes(s));
    drawn.forEach((d) => expect(d).toHaveLength(1));
    expect(new Set(drawn.flat()).size).toBe(4);
  });

  it("calibration-after-lesson: the three lines, verbatim, with equal weight", async () => {
    await open(named("calibration-after-lesson"));
    expect(screen.getByText("You expected Application. You reached Application.")).toBeInTheDocument();
    expect(screen.getByTestId("calibration-matched")).toHaveTextContent(copy.calibration.matched);
    expect(screen.getByTestId("calibration-over")).toHaveTextContent(copy.calibration.over);
    expect(screen.getByTestId("calibration-under")).toHaveTextContent(copy.calibration.under);
    const tags = ["matched", "over", "under"].map((k) => screen.getByTestId(`calibration-${k}`).querySelector("h2")!.tagName);
    expect(new Set(tags).size).toBe(1);
  });
});

describe("interactions (harness spec §4)", () => {
  it("exhausted-while-payment-confirming: never invited to buy what they already bought", async () => {
    await open(named("exhausted-while-payment-confirming"));
    expect(screen.getByTestId("upload-pending")).toHaveTextContent(copy.month.pendingBody);
    expect(screen.queryByText(copy.limits.seeTiers)).toBeNull();
    expect(screen.queryByText(/You have used all/)).toBeNull();
    // ...and can still open what they have.
    expect(screen.getByText("Cell Structure and Function").closest("a")).toHaveAttribute("href", "/me/lessons/l-cells");
  });

  it("confirming-while-renewal-due: the pending card holds the buy prompt's place", async () => {
    await open(named("confirming-while-renewal-due"));
    expect(screen.getByTestId("month-pending")).toBeInTheDocument();
    expect(screen.queryByText(copy.month.buyAnother)).toBeNull();
  });

  it("a learner on a pending payment who opens the tiers is shown it, not a payment", async () => {
    await open(named("payment-confirming"));
    window.history.pushState({}, "", "/me/plan/checkout/monthly_12");
    document.body.innerHTML = "";
    render(<App />);
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByTestId("checkout-already")).toHaveTextContent(copy.checkout.alreadyBody);
    expect(screen.queryByText(/Pay ₦/)).toBeNull();
  });
});
