import { useState } from "react";
import { Link } from "react-router-dom";
import { UploadSlot } from "../components/gates";
import { Shell } from "../components/Shell";
import { CopyHole } from "../components/ui";
import { copy } from "../copy";
import { useMeData } from "../data";
import type { LessonSummary } from "../api/types";

type Filter = (typeof copy.lessons.filters)[number];

// 20 Lessons Tab, for a learner whose lessons are their own uploads. The
// upload slot sits on top and carries 57's panels when a rule stops it.
export function Lessons() {
  const { data } = useMeData();
  const [filter, setFilter] = useState<Filter>("All");
  const progress = new Map(data.dashboard.recentProgress.map((p) => [p.lessonId, p.status]));

  const stateOf = (l: LessonSummary): Filter | "preparing" | "failed" => {
    if (l.status === "failed") return "failed";
    if (l.status === "pending" || l.status === "processing") return "preparing";
    const p = progress.get(l.id);
    if (p === "completed") return "Completed";
    if (p) return "In progress";
    return "Not started";
  };

  const shown = data.lessons.filter((l) => {
    const s = stateOf(l);
    return filter === "All" || s === filter;
  });
  const bySubject = new Map<string, LessonSummary[]>();
  for (const l of shown) {
    const key = l.subject ?? "";
    bySubject.set(key, [...(bySubject.get(key) ?? []), l]);
  }

  return (
    <Shell>
      <h1 className="h1">{copy.lessons.heading}</h1>
      <div style={{ marginBottom: 24 }}>
        <UploadSlot />
      </div>

      {data.lessons.length > 0 && (
        <div className="chips" role="tablist">
          {copy.lessons.filters.map((f) => (
            <button key={f} role="tab" aria-selected={filter === f} className={`chip${filter === f ? " on" : ""}`} onClick={() => setFilter(f)}>
              {f}
            </button>
          ))}
        </div>
      )}

      {[...bySubject.entries()].map(([subject, lessons]) => (
        <section key={subject} style={{ marginBottom: 20 }}>
          {subject && <h2 className="h2" style={{ marginBottom: 8 }}>{subject}</h2>}
          <div className="list">
            {lessons.map((l) => {
              const s = stateOf(l);
              if (s === "failed") {
                return (
                  <div key={l.id} className="list-row" data-testid="lesson-failed" style={{ display: "block" }}>
                    <div style={{ fontWeight: 500 }}>{l.title}</div>
                    <p className="ink" style={{ fontSize: 13.5, marginTop: 4 }}>{copy.lessons.couldNotPrepare}</p>
                  </div>
                );
              }
              if (s === "preparing") {
                return (
                  <div key={l.id} className="list-row" data-testid="lesson-preparing">
                    <div style={{ fontWeight: 500 }}>{l.title}</div>
                    <span style={{ display: "flex", alignItems: "center", gap: 10 }}>
                      <CopyHole width={110} note="lesson still being prepared" />
                      <span className="ring" style={{ width: 18, height: 18, borderWidth: 2 }} aria-hidden />
                    </span>
                  </div>
                );
              }
              return (
                <Link key={l.id} to={`/me/lessons/${l.id}`} className="list-row">
                  <div style={{ fontWeight: 500 }}>{l.title}</div>
                  {l.estimatedMinutes > 0 && <span className="aside">{copy.minutes(l.estimatedMinutes)}</span>}
                </Link>
              );
            })}
          </div>
        </section>
      ))}
    </Shell>
  );
}
