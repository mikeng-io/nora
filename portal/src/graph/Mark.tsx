import type { GraphKind, GraphRow } from "../api/proposed";

/** The mark a row has in the picture, for where it is spoken of. Its shape says what it is, how full a knot is how sure she is. */
export function Mark({ kind, row }: { kind: GraphKind; row?: GraphRow }) {
  const open = row?.state === "open";
  return (
    <svg className={open ? "gm open" : `gm ${kind}`} viewBox="0 0 20 20" aria-hidden="true">
      {kind === "item" && <path d="M4 10h12" strokeWidth="4" strokeLinecap="round" />}
      {kind === "aggregate" && <circle cx="10" cy="10" r="4.5" strokeWidth="3" />}
      {kind === "claim" && (row?.confidence === "low"
        ? <path d="M13.8 5.4a6 6 0 1 0 2 3.6" strokeWidth="2.4" strokeLinecap="round" />
        : <><circle cx="10" cy="10" r="6.5" className="full" />{row?.confidence === "medium" && <circle cx="10" cy="10" r="2.6" className="hole" />}</>)}
      {kind === "intention" && <><circle cx="10" cy="10" r="7" strokeWidth="2.2" /><circle cx="10" cy="10" r={open ? 3.6 : 2.4} className="full" /></>}
      {kind === "entity" && <rect x="4" y="4" width="12" height="12" rx="3" strokeWidth="2.2" />}
    </svg>
  );
}
