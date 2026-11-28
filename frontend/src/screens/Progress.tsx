import { useState } from "react";
import { Link } from "react-router-dom";
import { Shell } from "../components/Shell";
import { CopyHole, Panel } from "../components/ui";
import { copy } from "../copy";
import { useMeData } from "../data";
import { levelName, longDate } from "../format";
import { levelCells } from "../state/derive";
import type { ConceptLevels } from "../api/types";

// 22 Progress, on /me: the free tier gets 57's locked panel (a 200, never a
// fault). Paid tiers get each concept's highest level and, when the learner
// asks, all three levels. No score, percentage, grade or bar anywhere.
export function Progress() {
  const { data } = useMeData();

  if (data.progress.locked) {
    return (
      <Shell>
        <h1 className="h1">{copy.progress.heading}</h1>
        <div data-testid="progress-locked">
          <Panel action={<Link className="btn btn-primary" to="/me/plan/tiers">{copy.limits.seeIncluded}</Link>}>
            {copy.limits.progressLocked}
          </Panel>
        </div>
      </Shell>
    );
  }

  const concepts = data.mastery.concepts;
  return (
    <Shell>
      <h1 className="h1">{copy.progress.heading}</h1>
      {concepts.length === 0 ? null : (
        <section data-testid="progress-concepts">
          {concepts.map((c) => (
            <Concept key={c.conceptId} concept={c} />
          ))}
        </section>
      )}

      {data.progress.events && data.progress.events.length > 0 && (
        <section style={{ marginTop: 28 }} data-testid="progress-events">
          <div className="section-head">
            <h2 className="h2"><CopyHole width={160} note="heading over levels reached in the window" /></h2>
            {data.progress.since && data.progress.window === "rolling" && <span className="aside">{longDate(data.progress.since)}</span>}
          </div>
          <div className="list">
            {data.progress.events.map((e) => (
              <div key={`${e.conceptId}-${e.level}`} className="list-row">
                <span>{e.conceptName}</span>
                <span style={{ display: "flex", gap: 10, alignItems: "center" }}>
                  <span className="level-chip fill">{levelName(e.level)}</span>
                  <span className="aside">{longDate(e.reachedAt)}</span>
                </span>
              </div>
            ))}
          </div>
        </section>
      )}
    </Shell>
  );
}

function Concept({ concept }: { concept: ConceptLevels }) {
  const [open, setOpen] = useState(false);
  const cells = levelCells(concept);
  return (
    <div className="concept" data-testid={`concept-${concept.conceptId}`}>
      <button className="concept-head" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <span style={{ fontWeight: 600 }}>{concept.conceptName}</span>
        <span style={{ display: "flex", gap: 8, alignItems: "center" }}>
          {concept.level ? <span className="level-chip fill">{levelName(concept.level)}</span> : null}
          {concept.workingTowards ? <span className="level-chip outline">{levelName(concept.workingTowards)}</span> : null}
        </span>
      </button>
      {open && (
        <div className="levels">
          {cells.map((cell) => (
            <div key={cell.level} className={`level ${cell.state}`} data-state={cell.state} data-level={cell.level}>
              <span className="mark" aria-hidden />
              <span style={{ flex: 1 }}>{levelName(cell.level)}</span>
              <CopyHole width={54} note={`label for a level that is ${cell.state}`} />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
