import { useState } from "react";
import { Link } from "react-router-dom";
import { copy } from "../copy";
import { useMeData } from "../data";
import { longDate } from "../format";
import { guardianNotice, uploadGate } from "../state/derive";
import { CopyHole, Icon, Panel, WaitBadge } from "./ui";

/** 52 / 53: the guardian card. Same screen, the words change in place at fourteen days. */
export function GuardianCard() {
  const { data, source, reload } = useMeData();
  const notice = guardianNotice(data.who, data.consent);
  const [changing, setChanging] = useState(false);
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  // Carry on puts the card away for this visit; the navigation is the way
  // to look around (52's note), so nothing else is added.
  const [away, setAway] = useState(false);
  if (notice.kind === "none" || away) return null;

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    try {
      await fn();
      await reload();
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card" style={{ padding: 22, marginBottom: 20 }} data-testid={`guardian-${notice.kind}`}>
      <div style={{ display: "flex", gap: 16, alignItems: "flex-start" }}>
        <WaitBadge />
        <div style={{ flex: 1 }}>
          <h2 className="h2" style={{ marginBottom: 6 }}>{copy.guardian.heading}</h2>
          <p className="ink" style={{ fontSize: 14 }}>
            {notice.kind === "waiting" ? copy.guardian.waiting(notice.email) : copy.guardian.fourteen}
          </p>
          {changing ? (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void run(() => source.changeGuardian(email)).then(() => setChanging(false));
              }}
            >
              <label className="field-label" htmlFor="guardian-email">
                Your parent or guardian's email
              </label>
              <input id="guardian-email" className="field" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
              <div className="actions">
                <button className="btn btn-primary" disabled={busy || !email}>{copy.guardian.sendAgain}</button>
              </div>
            </form>
          ) : (
            <div className="actions">
              <button className="btn btn-primary" onClick={() => setAway(true)}>{copy.guardian.carryOn}</button>
              <button className="btn btn-secondary" disabled={busy} onClick={() => run(() => source.resendGuardian())}>
                {copy.guardian.sendAgain}
              </button>
              <button className="btn btn-text" onClick={() => setChanging(true)}>{copy.guardian.differentEmail}</button>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}

/**
 * Where a learner uploads. When uploading is open this is the drop region;
 * when a rule stops it, one of 57's four panels stands in its place. Never
 * greyed out: pressable, and it explains.
 */
export function UploadSlot() {
  const { data, source, reload } = useMeData();
  const gate = uploadGate(data.who, data.consent, data.usage, data.subscription, data.tiers);

  switch (gate.kind) {
    case "consent":
      return (
        <Panel action={<button className="btn btn-primary" onClick={() => source.resendGuardian().then(reload)}>{copy.guardian.sendAgain}</button>}>
          {copy.limits.consent(gate.email)}
        </Panel>
      );
    case "pending":
      // Allowance used while a payment is in flight: the pending card, not an upsell.
      return (
        <div className="card" data-testid="upload-pending">
          <h3 className="h2" style={{ marginBottom: 4 }}>{copy.month.pendingHeading}</h3>
          <p className="ink" style={{ fontSize: 14 }}>{copy.month.pendingBody}</p>
        </div>
      );
    case "upgrade":
      return (
        <Panel action={<Link className="btn btn-primary" to="/me/plan/tiers">{copy.limits.seeTiers}</Link>}>
          {copy.limits.lower(data.usage.allowance, longDate(gate.resetsAt), gate.next, gate.nextLessons)}
        </Panel>
      );
    case "contact":
      return (
        <Panel action={<Link className="btn btn-primary" to="/me/enquiry">{copy.limits.getInTouch}</Link>}>
          {copy.limits.top(longDate(gate.resetsAt))}
        </Panel>
      );
    case "open":
      return (
        <div
          data-testid="upload-open"
          style={{ border: "1.5px dashed rgba(59,63,110,0.35)", borderRadius: 12, padding: 18, display: "flex", alignItems: "center", gap: 14 }}
        >
          <span className="nav-item" style={{ margin: 0, padding: 0 }}><span className="icon" style={{ background: "var(--navy)", color: "var(--cream)" }}><Icon.upload /></span></span>
          <div style={{ flex: 1 }}>
            <CopyHole width={220} note="upload entry label (no /me upload screen is drawn yet)" />
          </div>
        </div>
      );
  }
}
