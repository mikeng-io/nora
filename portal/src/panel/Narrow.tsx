import { SlidersHorizontal } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { Below } from "./Below";
import { useOver } from "./over";
import { p } from "./words";

/** What is open while a list is narrowed, as its address has it. */
const FILTERS = "filters";
/** What a list is narrowed and put in order by, on a phone: one button that says how many of them hold, and all of them from below. */
export function Narrow({ chosen, onClear, children }: { chosen: number; onClear: () => void; children: ReactNode }) {
  const [over, to] = useOver();
  return (
    <>
      <Button variant="outline" aria-haspopup="dialog" onClick={() => to(FILTERS)}><SlidersHorizontal aria-hidden="true" />{chosen ? p("did.filtersOn", { count: chosen }) : p("did.filters")}</Button>
      <Below title={p("did.filters")} open={over === FILTERS} onOpen={(open) => to(open ? FILTERS : null)}>
        <div className="cp-narrow">{children}</div>
        {chosen > 0 && <Button variant="ghost" onClick={onClear}>{p("did.clear")}</Button>}
      </Below>
    </>
  );
}
