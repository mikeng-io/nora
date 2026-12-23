/** A thread with two knots: Threads' own mark, drawn in the icon set's stroke. */
export function Spool() {
  return (
    <svg className="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M7 3v18" />
      <circle cx="7" cy="8" r="2.5" />
      <circle cx="7" cy="16" r="2.5" />
      <path d="M13 8h8M13 16h5" />
    </svg>
  );
}

/** Threads that rise and come down again: the graph's own mark. */
export function Arches() {
  return (
    <svg className="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M3 19C3 3 14 3 14 19M9 19c0-11 12-11 12 0" />
      <path d="M2 21.5h20" strokeDasharray="1.5 3" />
    </svg>
  );
}

/** Threads that run to one knot: whether every part of Nora reaches her. */
export function Reaching() {
  return (
    <svg className="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M3 5c8 0 6 7 12.5 7M3 19c8 0 6-7 12.5-7M3 12h12.5" />
      <circle cx="18" cy="12" r="2.5" />
    </svg>
  );
}

/** Three loose threads, one of them knotted: what opens the places on a phone. */
export function Strands() {
  return (
    <svg className="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.75} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M3 6c4-2 6 2 10 .5S18 5 21 6M3 18c3 1 4-1 8-.5s6 2 10 0" />
      <path d="M3 12h18" />
      <circle cx="12" cy="12" r="3" style={{ fill: "var(--copper)", stroke: "none" }} />
    </svg>
  );
}
