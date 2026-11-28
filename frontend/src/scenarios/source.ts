// A scenario as a DataSource. Never touches the network: nothing seeded can
// reach a real guardian or a real payment (harness spec §5).

import type { CheckoutResult, DataSource, MeData } from "../api/source";
import { ApiError } from "../api/source";
import type { CheckoutStatusResponse } from "../api/types";
import type { Scenario } from "./index";

export function scenarioSource(scenario: Scenario): DataSource {
  let data: MeData = structuredClone(scenario.data);
  const checkouts: Record<string, CheckoutStatusResponse> = structuredClone(scenario.checkouts ?? {});

  return {
    mode: "scenario",
    async load() {
      return structuredClone(data);
    },
    async resendGuardian() {
      if (data.consent) data.consent.lastSentAt = scenario.now;
    },
    async changeGuardian(email) {
      if (data.consent) data.consent = { ...data.consent, guardianContact: email, lastSentAt: scenario.now };
    },
    async checkout(tier, payAgain = false): Promise<CheckoutResult> {
      const pending = data.subscription.pendingPayment;
      if (pending && !payAgain) return { kind: "pending" };
      // Stands in for Paystack: the "payment page" is the confirming return.
      const reference = `seed-ref-${tier}-${Object.keys(checkouts).length + 1}`;
      checkouts[reference] = { reference, tier, status: "pending" };
      data = { ...data, subscription: { ...data.subscription, pendingPayment: { reference, tier } } };
      return { kind: "redirect", checkout: { reference, authorizationUrl: `/me/billing/complete?reference=${reference}` } };
    },
    async checkoutStatus(reference) {
      const found = checkouts[reference];
      if (!found) throw new ApiError(404, undefined, "Not Found");
      return found;
    },
    async doublePaymentSeen() {
      data = { ...data, subscription: { ...data.subscription, doublePayment: undefined } };
    },
  };
}
