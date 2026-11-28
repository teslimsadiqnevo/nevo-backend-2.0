import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Shell } from "../components/Shell";
import { CopyHole, Icon, WaitBadge } from "../components/ui";
import { copy } from "../copy";
import { useMeData } from "../data";
import { longDate, naira, tierName } from "../format";
import { checkoutEntry, monthCard } from "../state/derive";
import type { TierKey } from "../api/types";

// 56 Subscription and Lapsed. Lapsed is not an error: same card, same
// button, same place; only the values differ. No auto-renew toggle.
export function Plan() {
  const { data, now, source, reload } = useMeData();
  const card = monthCard(data.subscription, now);
  const ended = !card.running && !!card.periodEnd;

  return (
    <Shell narrow>
      <h1 className="h1" style={{ marginTop: 24 }}>{copy.month.heading}</h1>
      <dl className="data-card" style={{ margin: 0 }} data-testid={card.running ? "month-running" : "month-free"}>
        <div className="data-row">
          <dt>{copy.month.whatYouHave}</dt>
          <dd>{card.tier === "free" ? tierName("free") : copy.month.lessonsAMonth(data.usage.allowance)}</dd>
        </div>
        {card.periodEnd && (
          <div className="data-row">
            <dt>{ended ? copy.month.endedOn : copy.month.endsOn}</dt>
            <dd>{longDate(card.periodEnd)}</dd>
          </div>
        )}
        <div className="data-row">
          <dt>{copy.month.usedThisMonth}</dt>
          <dd>{copy.month.usedOf(data.usage.used, data.usage.allowance)}</dd>
        </div>
      </dl>

      {card.doublePayment && (
        <DoublePayment
          periodEnd={card.doublePayment.periodEnd}
          tier={card.doublePayment.tier}
          onSeen={() => source.doublePaymentSeen().then(reload)}
        />
      )}

      <div style={{ marginTop: 16 }}>
        {card.prompt === "pending" ? (
          <div className="card" data-testid="month-pending" style={{ background: "rgba(154,156,203,0.22)" }}>
            <span className="wait-badge small" aria-hidden style={{ display: "block", marginBottom: 10 }} />
            <h2 className="h2" style={{ marginBottom: 4 }}>{copy.month.pendingHeading}</h2>
            <p className="ink" style={{ fontSize: 14 }}>{copy.month.pendingBody}</p>
          </div>
        ) : (
          <div data-testid="month-buy">
            {card.running && card.periodEnd && <p className="ink" style={{ fontSize: 14 }}>{copy.month.running(longDate(card.periodEnd))}</p>}
            {ended && card.periodEnd && <p className="ink" style={{ fontSize: 14 }}>{copy.month.lapsed(longDate(card.periodEnd))}</p>}
            <div className="actions">
              <Link className="btn btn-primary" to={card.tier === "free" ? "/me/plan/tiers" : `/me/plan/checkout/${card.tier}`}>
                {copy.month.buyAnother}
              </Link>
              <Link className="btn btn-secondary" to="/me/plan/tiers">{copy.month.seeTiers}</Link>
            </div>
          </div>
        )}
      </div>

      <div className="section-head" style={{ marginTop: 36 }}>
        <Link to="/me/calibration" className="back" style={{ margin: 0 }}>
          <CopyHole width={150} note="link from the profile to calibration history" />
        </Link>
      </div>
    </Shell>
  );
}

/** Both payments came through; both months are kept. The wording is not written yet. */
function DoublePayment({ periodEnd, tier, onSeen }: { periodEnd?: string; tier: TierKey; onSeen: () => void }) {
  return (
    <div className="card" data-testid="double-payment" style={{ marginTop: 16 }}>
      <h2 className="h2" style={{ marginBottom: 8 }}><CopyHole width={240} note="double payment heading" /></h2>
      <p style={{ marginBottom: 6 }}><CopyHole width={320} note="both payments went through and both months are yours" /></p>
      <dl className="data-card" style={{ margin: "10px 0 0", background: "var(--cream)" }}>
        <div className="data-row"><dt>{copy.month.whatYouHave}</dt><dd>{tierName(tier)}</dd></div>
        {periodEnd && <div className="data-row"><dt>{copy.month.endsOn}</dt><dd>{longDate(periodEnd)}</dd></div>}
      </dl>
      <div className="actions">
        <button className="btn btn-primary" onClick={onSeen}><CopyHole width={70} note="acknowledge button" /></button>
      </div>
    </div>
  );
}

// 54 Tiers. The current tier carries the navy border and says so; nothing greys out.
export function Tiers() {
  const { data } = useMeData();
  const entry = checkoutEntry(data.subscription);
  const current = data.subscription.tier;
  return (
    <Shell>
      <span className="eyebrow">{copy.tiers.eyebrow}</span>
      <h1 className="h1" style={{ margin: "6px 0 6px" }}>{copy.tiers.heading}</h1>
      <p className="ink" style={{ marginBottom: 24 }}>{copy.tiers.sub}</p>
      <div className="tier-grid">
        {data.tiers.tiers.map((t) => (
          <div key={t.key} className={`tier${t.key === current ? " current" : ""}`} data-testid={`tier-${t.key}`}>
            <div className="name">{tierName(t.key)}</div>
            {t.priceNaira ? (
              <div><span className="price">{naira(t.priceNaira)}</span> <span className="aside">{copy.tiers.aMonth}</span></div>
            ) : (
              <div className="aside">{copy.tiers.noCard}</div>
            )}
            <div><span className="count">{t.lessonsPerMonth}</span> <span className="aside">{copy.tiers.lessonsAMonth}</span></div>
            <p>{copy.tiers.body[t.key]}</p>
            {t.key === current ? (
              <span className="btn btn-secondary" aria-current="true">{copy.tiers.onThis}</span>
            ) : t.key === "free" ? null : (
              <Link className="btn btn-primary" to={entry.kind === "already" ? "/me/plan/checkout/already" : `/me/plan/checkout/${t.key}`}>
                {copy.tiers.choose(t.key)}
              </Link>
            )}
          </div>
        ))}
        <div className="tier">
          <div className="name">{copy.tiers.moreName}</div>
          <p>{copy.tiers.moreBody}</p>
          <p>{copy.tiers.moreLine}</p>
          <Link className="btn btn-secondary" to="/me/enquiry">{copy.tiers.getInTouch}</Link>
        </div>
      </div>
      <p className="aside" style={{ marginTop: 16 }}>{copy.tiers.footnote}</p>
    </Shell>
  );
}

// 55 Checkout: choosing, redirecting, and "a payment is already being confirmed".
export function Checkout({ tier, again = false }: { tier: string; again?: boolean }) {
  const { data, source } = useMeData();
  const navigate = useNavigate();
  const [phase, setPhase] = useState<"choose" | "redirecting" | "already" | "abandoned">(
    tier === "already" || checkoutEntry(data.subscription).kind === "already" ? "already" : "choose",
  );
  const t = data.tiers.tiers.find((x) => x.key === tier);

  const pay = async (payAgain = false) => {
    if (!t || t.key === "free") return;
    setPhase("redirecting");
    const result = await source.checkout(t.key, payAgain);
    if (result.kind === "pending") return setPhase("already");
    if (result.kind === "abandoned") return setPhase("abandoned");
    const url = result.checkout.authorizationUrl;
    // A scenario's "payment page" is our own return route; live goes to Paystack.
    if (url.startsWith("/")) navigate(url);
    else window.location.assign(url);
  };

  return (
    <Shell narrow>
      <Link to="/me/plan/tiers" className="back"><Icon.chevronLeft /> {copy.checkout.eyebrow}</Link>
      {phase === "already" && (
        <Waiting testid="checkout-already" heading={copy.checkout.alreadyHeading} body={copy.checkout.alreadyBody} />
      )}
      {phase === "redirecting" && (
        <div style={{ display: "grid", placeItems: "center", gap: 16, paddingTop: 40 }} data-testid="checkout-redirecting">
          <span className="ring" aria-hidden />
          <p className="ink">{copy.checkout.redirecting}</p>
        </div>
      )}
      {phase === "abandoned" && (
        <div data-testid="checkout-abandoned">
          <h1 className="h1">{copy.checkout.abandonedHeading}</h1>
          <p className="ink">{copy.checkout.abandonedBody}</p>
          <div className="actions">
            <button className="btn btn-primary" onClick={() => pay(true)}>{copy.checkout.startAgain}</button>
          </div>
        </div>
      )}
      {phase === "choose" && t && t.priceNaira && (
        <div data-testid="checkout-choose">
          <h1 className="h1">{copy.checkout.heading(t.key)}</h1>
          <dl className="data-card" style={{ margin: 0 }}>
            <div className="data-row"><dt>{copy.checkout.whatYouGet}</dt><dd>{copy.month.lessonsAMonth(t.lessonsPerMonth)}</dd></div>
            <div className="data-row"><dt>{copy.checkout.whatItCosts}</dt><dd>{naira(t.priceNaira)}</dd></div>
          </dl>
          <div className="section-head"><h2 className="h2">{copy.checkout.payWith}</h2></div>
          <div className="list">
            {copy.checkout.methods.map((m) => <div key={m} className="list-row">{m}</div>)}
          </div>
          <div className="actions">
            <button className="btn btn-primary btn-block" onClick={() => pay(again)} disabled={!data.tiers.purchasable}>
              {copy.checkout.pay(t.priceNaira)}
            </button>
          </div>
          <p className="aside" style={{ marginTop: 12 }}>{copy.checkout.footnote}</p>
        </div>
      )}
    </Shell>
  );
}

function Waiting({ heading, body, testid, action = true }: { heading: string; body: string; testid: string; action?: boolean }) {
  return (
    <div data-testid={testid} style={{ display: "grid", gap: 14 }}>
      <WaitBadge />
      <h1 className="h1" style={{ margin: 0 }}>{heading}</h1>
      <p className="ink">{body}</p>
      {action && (
        <div className="actions"><Link className="btn btn-primary" to="/me/lessons">{copy.checkout.backToLessons}</Link></div>
      )}
    </div>
  );
}

// The return from Paystack (PAYSTACK_ME_CALLBACK_URL ends /me/billing/complete).
// Polls while pending; resolves in place into paid, failed or abandoned. The
// month is only ever granted by the webhook or Paystack's own answer.
export function BillingComplete({ reference }: { reference: string | null }) {
  const { source, reload } = useMeData();
  const navigate = useNavigate();
  const [status, setStatus] = useState<string>("loading");
  const [tier, setTier] = useState<string>();
  // Start again over an abandoned checkout is a new payment by intent
  // (payAgain), so the backend does not refuse it with payment_abandoned.
  const startAgain = () => navigate(tier ? `/me/plan/checkout/${tier}?again=1` : "/me/plan/tiers");
  const retry = () => navigate(tier ? `/me/plan/checkout/${tier}` : "/me/plan/tiers");

  useEffect(() => {
    if (!reference) return setStatus("missing");
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const r = await source.checkoutStatus(reference);
        if (stop) return;
        setStatus(r.status);
        setTier(r.tier);
        if (r.status === "pending") timer = setTimeout(tick, 5000);
        else void reload();
      } catch {
        if (!stop) timer = setTimeout(tick, 10000);
      }
    };
    void tick();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [reference, source, reload]);

  return (
    <Shell narrow>
      <span className="eyebrow">{copy.checkout.eyebrow}</span>
      <div style={{ marginTop: 32 }}>
        {status === "loading" && <span className="ring" aria-label="Loading" />}
        {status === "pending" && <Waiting testid="return-confirming" heading={copy.checkout.confirmingHeading} body={copy.checkout.confirmingBody} />}
        {status === "success" && (
          <div data-testid="return-paid" style={{ display: "grid", gap: 14 }}>
            <span className="paid-mark"><Icon.check /></span>
            <h1 className="h1" style={{ margin: 0 }}>{copy.checkout.paidHeading}</h1>
            <p className="ink">{copy.checkout.paidBody}</p>
            <div className="actions"><Link className="btn btn-primary" to="/me/lessons">{copy.checkout.startLearning}</Link></div>
          </div>
        )}
        {status === "failed" && (
          <div data-testid="return-failed">
            <p style={{ fontSize: 17 }}>{copy.checkout.failed}</p>
            <div className="actions">
              <button className="btn btn-primary" onClick={retry}>{copy.checkout.tryAgain}</button>
              <button className="btn btn-secondary" onClick={retry}>{copy.checkout.differentMethod}</button>
            </div>
          </div>
        )}
        {status === "abandoned" && (
          <div data-testid="return-abandoned">
            <h1 className="h1">{copy.checkout.abandonedHeading}</h1>
            <p className="ink">{copy.checkout.abandonedBody}</p>
            <div className="actions">
              <button className="btn btn-primary" onClick={startAgain}>{copy.checkout.startAgain}</button>
            </div>
          </div>
        )}
        {status === "missing" && <CopyHole width={260} note="return from payment without a reference" />}
      </div>
    </Shell>
  );
}
