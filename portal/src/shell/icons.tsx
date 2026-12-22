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
