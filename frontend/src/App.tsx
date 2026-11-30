import { useMemo, useState } from "react";
import { BrowserRouter, Link, MemoryRouter, Navigate, Route, Routes, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { live, signOut, token } from "./api/live";
import { ApiError } from "./api/source";
import { Loading } from "./components/ui";
import { DataProvider, useMe } from "./data";
import { SCENARIOS, scenarioByName, type Scenario } from "./scenarios";
import { scenarioSource } from "./scenarios/source";
import { Home } from "./screens/Home";
import { Lessons } from "./screens/Lessons";
import { Calibration, Downloads, Enquiry, LessonOpen, SignIn } from "./screens/Other";
import { BillingComplete, Checkout, Plan, Tiers } from "./screens/Plan";
import { Progress } from "./screens/Progress";

const SCENARIO_KEY = "nevo.me.scenario";

const remembered = {
  get(): string | null {
    try {
      return sessionStorage.getItem(SCENARIO_KEY);
    } catch {
      return null;
    }
  },
  set(name: string | null) {
    try {
      if (name) sessionStorage.setItem(SCENARIO_KEY, name);
      else sessionStorage.removeItem(SCENARIO_KEY);
    } catch {
      /* the scenario then lasts only as long as the URL carries it */
    }
  },
};

/**
 * The scenario viewer build (npm run build:viewer): scenarios only, routed
 * in memory so it runs as a single static page with no server behind it.
 * No sign-in, no live mode, nothing that could reach the network.
 */
export const SCENARIOS_ONLY = import.meta.env.VITE_SCENARIOS_ONLY === "true";

export function App() {
  if (SCENARIOS_ONLY) {
    return (
      <MemoryRouter initialEntries={["/scenarios"]}>
        <Root />
      </MemoryRouter>
    );
  }
  return (
    <BrowserRouter>
      <Root />
    </BrowserRouter>
  );
}

/** Live or scenario, decided once per change: ?scenario=<name> wins, then the tab's memory. */
function Root() {
  const [params] = useSearchParams();
  const fromUrl = params.get("scenario");
  if (fromUrl !== null) remembered.set(fromUrl || null);
  const scenario = scenarioByName(fromUrl ?? remembered.get());
  const location = useLocation();

  if (location.pathname === "/scenarios") return <ScenarioIndex />;
  if (SCENARIOS_ONLY && !scenario) return <Navigate to="/scenarios" replace />;
  if (location.pathname === "/sign-in") return <SignIn />;
  if (!scenario && !token.get()) return <Navigate to="/sign-in" replace />;

  // Reset re-mounts the scenario from its starting state.
  const reset = (location.state as { reset?: number } | null)?.reset ?? 0;
  return <Mounted key={`${scenario?.name ?? "live"}:${reset}`} scenario={scenario} />;
}

function Mounted({ scenario }: { scenario?: Scenario }) {
  const source = useMemo(() => (scenario ? scenarioSource(scenario) : live), [scenario]);
  return (
    <DataProvider source={source} scenario={scenario}>
      <Gate />
      {scenario && <ScenarioBar scenario={scenario} />}
    </DataProvider>
  );
}

function Gate() {
  const { data, error } = useMe();
  if (error) {
    if (error instanceof ApiError && error.status === 401) {
      signOut();
      return <Navigate to="/sign-in" replace />;
    }
    return (
      <div className="center-page">
        <p className="ink">Could not load: {error instanceof Error ? error.message : String(error)}</p>
      </div>
    );
  }
  if (!data) return <Loading />;
  return (
    <Routes>
      <Route path="/" element={<Navigate to="/me" replace />} />
      <Route path="/me" element={<Home />} />
      <Route path="/me/lessons" element={<Lessons />} />
      <Route path="/me/lessons/:id" element={<LessonOpen />} />
      <Route path="/me/progress" element={<Progress />} />
      <Route path="/me/downloads" element={<Downloads />} />
      <Route path="/me/plan" element={<Plan />} />
      <Route path="/me/plan/tiers" element={<Tiers />} />
      <Route path="/me/plan/checkout/:tier" element={<CheckoutRoute />} />
      <Route path="/me/billing/complete" element={<BillingRoute />} />
      <Route path="/me/calibration" element={<Calibration />} />
      <Route path="/me/enquiry" element={<Enquiry />} />
      <Route path="*" element={<Navigate to="/me" replace />} />
    </Routes>
  );
}

function CheckoutRoute() {
  const { tier = "" } = useParams();
  const [params] = useSearchParams();
  return <Checkout key={tier} tier={tier} again={params.get("again") === "1"} />;
}

function BillingRoute() {
  const [params] = useSearchParams();
  return <BillingComplete reference={params.get("reference")} />;
}

// ------------------------------------------------------------ scenarios

/** The list Lydia opens: every named state, grouped by the axis it sits on. */
function ScenarioIndex() {
  const groups = [...new Set(SCENARIOS.map((s) => s.group))];
  return (
    <div className="content" style={{ maxWidth: 860 }}>
      <span className="eyebrow">Nevo · /me · internal</span>
      <h1 className="h1" style={{ marginTop: 6 }}>Scenarios</h1>
      <p className="ink" style={{ marginBottom: 28 }}>
        Each one opens the learner dashboard in exactly that state, held in this browser tab. Nothing here reaches the backend, a guardian or a payment.
      </p>
      {groups.map((g) => (
        <section key={g} style={{ marginBottom: 24 }}>
          <h2 className="h2" style={{ marginBottom: 8 }}>{g}</h2>
          <div className="list">
            {SCENARIOS.filter((s) => s.group === g).map((s) => (
              <Link key={s.name} className="list-row" to={withScenario(s)} style={{ display: "block" }}>
                <div style={{ fontWeight: 500 }}>{s.title}</div>
                <div className="aside">{s.claim}</div>
                <div className="eyebrow" style={{ marginTop: 4, textTransform: "none" }}>{s.name}</div>
              </Link>
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}

const withScenario = (s: Scenario) => `${s.path}${s.path.includes("?") ? "&" : "?"}scenario=${s.name}`;

function ScenarioBar({ scenario }: { scenario: Scenario }) {
  const navigate = useNavigate();
  // Collapsed on a phone, where it would sit over the content being looked at.
  const [min, setMin] = useState(() => typeof window !== "undefined" && window.innerWidth < 761);
  if (min) {
    return (
      <div className="scenario-bar min">
        <button className="link" onClick={() => setMin(false)}>Scenario: {scenario.name}</button>
      </div>
    );
  }
  return (
    <div className="scenario-bar" role="complementary" aria-label="Scenario">
      <div style={{ display: "flex", justifyContent: "space-between" }}>
        <span className="mono">SCENARIO</span>
        <button className="link" onClick={() => setMin(true)}>Hide</button>
      </div>
      <select
        aria-label="Scenario"
        value={scenario.name}
        onChange={(e) => {
          const next = scenarioByName(e.target.value);
          if (next) navigate(withScenario(next));
        }}
      >
        {SCENARIOS.map((s) => (
          <option key={s.name} value={s.name}>{s.group} · {s.title}</option>
        ))}
      </select>
      <div style={{ opacity: 0.85, marginBottom: 8 }}>{scenario.claim}</div>
      <div style={{ display: "flex", gap: 14 }}>
        <Link to="/scenarios">All scenarios</Link>
        <Link to={withScenario(scenario)} state={{ reset: Date.now() }}>Reset</Link>
        {!SCENARIOS_ONLY && <a href="/me?scenario=">Leave</a>}
      </div>
    </div>
  );
}
