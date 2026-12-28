import { SlidersHorizontal } from "lucide-react";
import { useLayoutEffect, useRef, type ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { Below } from "./Below";
import { VIEWS } from "./names";
import { useOver } from "./over";
import { useView } from "./view";
import { p } from "./words";

/** What is open while a list is narrowed, as its address has it. */
const FILTERS = "filters";
/** What a list is narrowed and put in order by, on a phone: one button that says how many of them hold, and all of them from below. */
export function Narrow({ chosen, onClear, children }: { chosen: number; onClear: () => void; children: ReactNode }) {
  const [view, show] = useView(), sheet = useOver({ only: FILTERS }), chose = useRef<typeof view>(undefined);
  // What is chosen there holds at once and is to be saved by nothing, but the step back that closes it leads to the address from before it.
  useLayoutEffect(() => {
    const was = chose.current;
    chose.current = view.over === FILTERS ? view : undefined;
    if (was && !chose.current && VIEWS.some((k) => k !== "over" && was[k] !== view[k])) show({ ...Object.fromEntries(VIEWS.map((k) => [k, was[k]])), over: undefined });
  });
  return (
    <>
      <Button variant="outline" aria-haspopup="dialog" onClick={() => sheet.to(FILTERS)}><SlidersHorizontal aria-hidden="true" />{chosen ? p("did.filtersOn", { count: chosen }) : p("did.filters")}</Button>
      <Below id={FILTERS} title={p("did.filters")} sheet={sheet}>
        <div className="cp-narrow">{children}</div>
        {chosen > 0 && <Button variant="ghost" onClick={onClear}>{p("did.clear")}</Button>}
      </Below>
    </>
  );
}
