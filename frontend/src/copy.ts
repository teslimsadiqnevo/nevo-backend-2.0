// Every learner-facing string on /me, verbatim from the approved sources:
//   docs/me/Nevo_Me_Copy_24Nov.md (Lydia, 24 Nov)
//   nevo-design/Individual Learner/{19,52,53,54,55,55b,56,57,58}.dc.html
// Nothing here is paraphrased. Where no approved wording exists the screen
// draws a copy hole (<CopyHole/>) instead of inventing a line, per the design
// standard: a hole that can be seen gets written; a guessed line never does.

import { levelName, longDate, naira, tierName } from "./format";
import type { Level, TierKey } from "./api/types";

export const copy = {
  home: {
    welcome: (first: string) => `Welcome back, ${first}`,
    never: "Upload something to study and your first lesson appears here.",
    finished: "You're all caught up. Nice and steady - come back any time.",
    waitingEyebrow: "Here when you're ready",
    waitingLine: "It's right where you left it. There's no rush.",
    todaysLessons: "Today's lessons",
    ready: (n: number) => `${n} ready`,
    reviewHeading: "Review",
    reviewAside: "A quick look back",
    reviewOne: "Something from last week is ready for a quick review",
    reviewSeveral: "A few things from last week are ready for a quick review",
    startReview: "Start a review",
    seeReady: "See what's ready",
  },
  minutes: (n: number) => `About ${n} min`,

  // Lydia, 2 Dec. On the Plan screen until dismissed, never emailed.
  doublePayment: {
    heading: "You've paid for two months",
    body: "Two payments came through, so the month after this one is already paid for. You do not need to pay again until it ends.",
    // Lydia, 4 Dec: the card states a fact and asks nothing, so the button only dismisses it.
    seen: "Got it",
  },

  guardian: {
    heading: "Waiting for your guardian",
    waiting: (email: string) =>
      `We have sent ${email} a page to read and agree to. You can take your onboarding and look around while you wait. Uploading your own material is the one thing that needs their consent first.`,
    fourteen:
      "Your guardian has not answered yet. You can send it again, or use a different email if that one was wrong. Everything you have done so far is saved, and uploading will open as soon as they agree.",
    carryOn: "Carry on",
    sendAgain: "Send it again",
    differentEmail: "Use a different email",
  },

  limits: {
    consent: (email: string) =>
      `Uploading opens once your guardian agrees. We sent ${email} a page to read, and you can send it again from here.`,
    lower: (n: number, reset: string, next: TierKey, nextN: number) =>
      `You have used all ${n} of your lessons for this month. They reset on ${reset}. If you need more before then, ${tierName(next)} gives you ${nextN} lessons a month.`,
    top: (reset: string) =>
      `You have used all 25 of your lessons for this month. They reset on ${reset}. If you need more than 25 a month, tell us what you are working on and we will find a way.`,
    seeTiers: "See the tiers",
    getInTouch: "Get in touch",
    progressLocked:
      "Nevo is already following how your mastery is building across every concept you have worked on, and bringing concepts back when they are ready. The ₦2,499 tier shows you the picture: which of the three levels you have reached on each concept, and how it has moved over the last 90 days.",
    seeIncluded: "See what's included",
  },

  month: {
    heading: "Your Nevo month",
    whatYouHave: "What you have",
    endsOn: "Ends on",
    endedOn: "Ended on",
    usedThisMonth: "Used this month",
    usedOf: (used: number, of: number) => `${used} of ${of}`,
    lessonsAMonth: (n: number) => `${n} lessons a month`,
    running: (end: string) =>
      `Nothing renews on its own. Buy another month before ${end} and your lessons carry on without a break.`,
    lapsed: (end: string) =>
      `Your month ended on ${end}. Your lessons are all still here and you can keep opening them, and your progress comes back into view when you buy another month.`,
    buyAnother: "Buy another month",
    seeTiers: "See the tiers",
    pendingHeading: "Your payment is still being confirmed",
    pendingBody:
      "We have not had confirmation of your payment yet. This can take longer when the money comes by bank transfer. You do not need to pay again. Your lessons unlock as soon as the payment is confirmed.",
  },

  tiers: {
    eyebrow: "Your plan",
    heading: "How many lessons a month?",
    sub: "You can change this whenever you like, and nothing renews on its own.",
    noCard: "No card needed.",
    aMonth: "a month",
    lessonsAMonth: "lessons a month",
    body: {
      free: "Three lessons a month, so you can see how Nevo teaches you. Your mastery is tracked from your first lesson, and Standard shows it to you.",
      monthly_12:
        "Twelve lessons a month, and your progress across every concept you have worked on. Ninety days of history, so you can see how a subject has moved.",
      monthly_25:
        "Twenty five lessons a month, and everything you have ever studied. Your whole history, with nothing dropping off.",
    } as Record<TierKey, string>,
    onThis: "You are on this one",
    choose: (key: TierKey) => `Choose ${tierName(key)}`,
    moreName: "More",
    moreBody: "More than twenty five lessons a month, or a group, a centre or a school.",
    moreLine: "Tell us what you are working on and we will find a way.",
    getInTouch: "Get in touch",
    footnote: "Lessons are counted per month and do not roll over.",
  },

  checkout: {
    eyebrow: "Your plan",
    heading: (key: TierKey) => `Buy a month of ${tierName(key)}`,
    whatYouGet: "What you get",
    whatItCosts: "What it costs",
    payWith: "Pay with",
    methods: ["Card", "Bank transfer", "USSD"],
    pay: (price: number) => `Pay ${naira(price)}`,
    footnote: "Your month starts as soon as the payment goes through, and nothing renews on its own.",
    redirecting: "Taking you to the payment page.",
    paidHeading: "Your month has started.",
    paidBody: "Your lessons are ready now, and nothing renews on its own.",
    startLearning: "Start learning",
    failed: "That payment didn't go through. You can try again, or use a different method.",
    tryAgain: "Try again",
    differentMethod: "Use a different method",
    alreadyHeading: "You already have a payment being confirmed",
    alreadyBody:
      "A payment you made is still being confirmed, so you do not need to pay again. Your lessons unlock as soon as it comes through.",
    confirmingHeading: "Confirming your payment",
    confirmingBody:
      "You have paid and we are confirming it now. This usually takes a few minutes. This page updates on its own, so you can wait here or come back later. Nothing else is needed from you.",
    backToLessons: "Back to lessons",
    abandonedHeading: "You didn't finish that payment",
    abandonedBody:
      "Nothing has been taken. You can start again here. If you still have the old payment page open, close it, because paying on that one as well would charge you twice.",
    startAgain: "Start again",
  },

  calibration: {
    heading: (expected: Level, reached: Level) =>
      `You expected ${levelName(expected)}. You reached ${levelName(reached)}.`,
    youExpected: "You expected",
    youReached: "You reached",
    matched: "That is where you expected to land.",
    over: "You expected to go further on this one.",
    under: "You went further than you expected.",
  },

  lessons: {
    heading: "Lessons",
    filters: ["All", "In progress", "Not started", "Completed"] as const,
    couldNotPrepare:
      "Nevo could not prepare this one. Try uploading it again, and if it still does not work, send it to us and we will look at it.",
  },

  progress: {
    heading: "Progress",
  },

  nav: { home: "Home", lessons: "Lessons", progress: "Progress", downloads: "Downloads", collapse: "Collapse" },
  profile: "Profile",
};

export { longDate };
