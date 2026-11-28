import { Link } from "react-router-dom";
import { GuardianCard } from "../components/gates";
import { Shell } from "../components/Shell";
import { Icon } from "../components/ui";
import { copy } from "../copy";
import { useMeData } from "../data";
import { homeState } from "../state/derive";
import type { LessonSummary } from "../api/types";

// 19 Home Dashboard. Four states, no reminder, nudge, streak or days-since
// count in any of them.
export function Home() {
  const { data } = useMeData();
  const state = homeState(data.dashboard, data.lessons);
  const first = data.who.firstName ?? data.dashboard.student.firstName ?? "";

  return (
    <Shell>
      <h1 className="h1">{copy.home.welcome(first)}</h1>
      <GuardianCard />

      {state.kind === "never" && <Line testid="home-never">{copy.home.never}</Line>}
      {state.kind === "finished" && <Line testid="home-finished">{copy.home.finished}</Line>}

      {state.kind === "inprogress" && (
        <section data-testid="home-inprogress">
          <div className="section-head"><h2 className="h2">{copy.home.waitingEyebrow}</h2></div>
          <Link to={`/me/lessons/${state.waiting.lessonId}`} className="waiting-card" style={{ textDecoration: "none", color: "inherit" }}>
            <div>
              <div style={{ fontWeight: 600 }}>{state.waiting.title}</div>
              {state.waiting.subject && <div className="aside">{state.waiting.subject}</div>}
              <p className="ink" style={{ fontSize: 14, marginTop: 8 }}>{copy.home.waitingLine}</p>
            </div>
          </Link>
        </section>
      )}

      {(state.kind === "outstanding" || state.kind === "inprogress") && state.ready.length > 0 && (
        <TodaysLessons lessons={state.ready} />
      )}
    </Shell>
  );
}

function Line({ children, testid }: { children: string; testid: string }) {
  return (
    <div className="card" data-testid={testid} style={{ display: "flex", gap: 14, alignItems: "center" }}>
      <span className="wait-badge small" aria-hidden />
      <p>{children}</p>
    </div>
  );
}

export function TodaysLessons({ lessons }: { lessons: LessonSummary[] }) {
  return (
    <section data-testid="home-outstanding">
      <div className="section-head">
        <h2 className="h2">{copy.home.todaysLessons}</h2>
        <span className="aside">{copy.home.ready(lessons.length)}</span>
      </div>
      <div className="lesson-grid">
        {lessons.map((l) => (
          <Link key={l.id} to={`/me/lessons/${l.id}`} className="lesson-tile">
            <div className="thumb"><Icon.book /></div>
            <div className="body">
              <div className="title">{l.title}</div>
              {l.estimatedMinutes > 0 && <div className="meta">{copy.minutes(l.estimatedMinutes)}</div>}
            </div>
          </Link>
        ))}
      </div>
    </section>
  );
}
