import type { ReactNode } from "react";

/** One matter that is yours to control. */
export function Pane({ title, note, children }: { title?: string; note?: string; children: ReactNode }) {
  return (
    <section className="pane">
      {title && <h2>{title}</h2>}
      {note && <p className="small soft">{note}</p>}
      {children}
    </section>
  );
}

/** One thing in a pane: its mark, what it is, and what can be done with it. With an `id` its line has one too, for what tells its buttons from those of the next. */
export function Row({ mark, name, id, line, here = false, children }: { mark: ReactNode; name: string; id?: string; line: ReactNode; here?: boolean; children?: ReactNode }) {
  return (
    <div className="row1">
      <span className="tile" data-here={here || undefined}>{mark}</span>
      <div><b id={id}>{name}</b><div className="small soft" id={id && `${id}-line`}>{line}</div></div>
      {children}
    </div>
  );
}
