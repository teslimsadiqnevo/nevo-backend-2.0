import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { signIn } from "../api/live";
import { ApiError } from "../api/source";
import { Shell } from "../components/Shell";
import { CopyHole, Icon } from "../components/ui";
import { copy } from "../copy";
import { useMeData } from "../data";
import { levelName } from "../format";
import { calibrationLine } from "../state/derive";

// 58 Calibration. Matched, over and under carry equal weight; the levels are
// chips, outline for what was expected and fill for what happened. No figure.
export function Calibration() {
  const { data } = useMeData();
  const titles = new Map(data.lessons.map((l) => [l.id, l.title]));
  const answered = data.calibration.filter((c) => c.answered);
  return (
    <Shell narrow>
      {answered.length === 0 && <CopyHole width={260} note="calibration with nothing answered yet" />}
      <div className="stack">
        {answered.map((c, i) => {
          const line = calibrationLine(c);
          return (
            <article key={`${c.lessonId}-${i}`} className="card" style={{ padding: 22 }} data-testid={`calibration-${line}`}>
              {titles.get(c.lessonId) && <div className="aside" style={{ marginBottom: 8 }}>{titles.get(c.lessonId)}</div>}
              <h2 style={{ fontSize: 20, fontWeight: 600, marginBottom: 14 }}>
                {c.reached ? copy.calibration.heading(c.predicted, c.reached) : <CopyHole width={300} note="expected a level and reached none" />}
              </h2>
              <div style={{ display: "flex", gap: 24, flexWrap: "wrap", marginBottom: 14 }}>
                <div>
                  <div className="aside" style={{ marginBottom: 6 }}>{copy.calibration.youExpected}</div>
                  <span className="level-chip outline">{levelName(c.predicted)}</span>
                </div>
                <div>
                  <div className="aside" style={{ marginBottom: 6 }}>{copy.calibration.youReached}</div>
                  {c.reached ? <span className="level-chip fill">{levelName(c.reached)}</span> : <CopyHole width={90} note="no level reached" />}
                </div>
              </div>
              <p className="ink">
                {line === "matched" && copy.calibration.matched}
                {line === "over" && copy.calibration.over}
                {line === "under" && copy.calibration.under}
                {line === "none" && <CopyHole width={240} note="line when no level was reached" />}
              </p>
            </article>
          );
        })}
      </div>
    </Shell>
  );
}

// Downloads is in the navigation on every frame, but offline packages are a
// top-tier feature not built for /me (account_scope.py). Nothing is invented.
export function Downloads() {
  return (
    <Shell>
      <h1 className="h1">{copy.nav.downloads}</h1>
      <div className="panel" data-testid="downloads-unwritten"><CopyHole width={320} note="downloads on /me: offline is not open on this route yet" /></div>
    </Shell>
  );
}

// 60 Enquiry Route is drawn in the design folder; this build routes to it
// and holds the place rather than redrawing it from memory.
export function Enquiry() {
  return (
    <Shell narrow>
      <Link to="/me/plan/tiers" className="back"><Icon.chevronLeft /> {copy.tiers.eyebrow}</Link>
      <p className="ink">{copy.tiers.moreLine}</p>
      <div style={{ marginTop: 16 }}><CopyHole width={280} note="60 Enquiry Route form, not built in this pass" /></div>
    </Shell>
  );
}

export function LessonOpen() {
  // The lesson player is Yinka's surface (17 Lesson Player); this dashboard
  // links to it by id and stops there.
  return (
    <Shell narrow>
      <Link to="/me/lessons" className="back"><Icon.chevronLeft /> {copy.nav.lessons}</Link>
      <CopyHole width={240} note="lesson player hand-off (17 Lesson Player lives in the main app)" />
    </Shell>
  );
}

// 00 Student Login, for live mode. Email and password on one screen, one Continue.
export function SignIn() {
  const navigate = useNavigate();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  return (
    <div className="center-page">
      <form
        className="sign-in"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError(undefined);
          try {
            await signIn(email, password);
            navigate("/me");
          } catch (err) {
            setError(err instanceof ApiError && err.status === 429 ? "Too many attempts. Please wait before trying again." : "authentication_failed");
          } finally {
            setBusy(false);
          }
        }}
      >
        <img src="/nevo-logo.png" alt="Nevo" style={{ height: 32, marginBottom: 32 }} />
        <label className="field-label" htmlFor="email">Email</label>
        <input id="email" className="field" type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required />
        <label className="field-label" htmlFor="password">Password</label>
        <input id="password" className="field" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
        <div className="actions">
          <button className="btn btn-primary btn-block" disabled={busy || !email || !password}>Continue</button>
        </div>
        {error && <p className="error-line" role="alert">{error === "authentication_failed" ? <CopyHole width={240} note="sign-in failed line (see 00 Student Login)" /> : error}</p>}
        <p className="aside" style={{ marginTop: 24 }}>
          Looking at a state rather than an account? <Link to="/scenarios">Open a scenario</Link>
        </p>
      </form>
    </div>
  );
}
