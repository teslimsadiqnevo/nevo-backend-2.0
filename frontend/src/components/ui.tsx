import type { ReactNode } from "react";

const svg = (path: ReactNode) => (
  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
    {path}
  </svg>
);

export const Icon = {
  home: () => svg(<><path d="M3 10.5 12 3l9 7.5" /><path d="M5 9.5V21h14V9.5" /></>),
  lessons: () => svg(<><path d="M5 4h11a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3z" /><path d="M5 17a3 3 0 0 1 3-3h11" /></>),
  progress: () => svg(<><path d="M3 17l6-6 4 4 8-8" /><path d="M15 7h6v6" /></>),
  downloads: () => svg(<><path d="M12 4v11" /><path d="m7 10 5 5 5-5" /><path d="M5 20h14" /></>),
  chevronLeft: () => svg(<path d="m15 18-6-6 6-6" />),
  check: () => svg(<path d="m5 12 5 5 9-10" />),
  clock: () => svg(<><circle cx="12" cy="12" r="8.5" /><path d="M12 7.5V12l3 2" /></>),
  book: () => svg(<><path d="M4 5h6a2 2 0 0 1 2 2v12a2 2 0 0 0-2-2H4z" /><path d="M20 5h-6a2 2 0 0 0-2 2v12a2 2 0 0 1 2-2h6z" /></>),
  upload: () => svg(<><path d="M12 16V5" /><path d="m7 10 5-5 5 5" /><path d="M5 20h14" /></>),
};

/**
 * Wording nobody has written yet, drawn as the flat pill-bar the design
 * standard uses (never a dashed box). `note` says what belongs there, for
 * the person reading the screen; it is the hole's accessible name.
 */
export function CopyHole({ width = 180, note }: { width?: number; note: string }) {
  return <span className="copy-hole" style={{ width }} role="img" aria-label={`Unwritten: ${note}`} title={`Unwritten: ${note}`} data-copy-hole={note} />;
}

/** The house treatment for a rule rather than a fault (57): a violet panel with one route onward. */
export function Panel({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return (
    <div className="panel" role="status">
      <div className="row">
        <p>{children}</p>
        {action}
      </div>
    </div>
  );
}

export function WaitBadge() {
  return <span className="wait-badge" aria-hidden />;
}

export function Loading() {
  return (
    <div className="center-page" aria-busy="true">
      <span className="ring" aria-label="Loading" />
    </div>
  );
}
