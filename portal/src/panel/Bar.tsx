import { Link } from "@tanstack/react-router";
import { ChevronLeft, Search } from "lucide-react";
import type { ReactNode } from "react";
import { jump } from "../shell/Jump";
import type { PageName } from "./names";
import { addressOf } from "./pages";
import { titled } from "./title";
import { useCameFrom, useView } from "./view";
import { p } from "./words";

/** The foot of the panel on a phone. It keeps its own place below the page, so nothing is ever under it, and holds what else would scroll away: what is open, the way back, the search, and the portal's own button for going anywhere in the corner where the portal has it. */
export function Bar({ page, name, inside, children }: { page: PageName | undefined; /** What this instance is called. */ name: string; /** Whether one thing of the page is open and not the page. */ inside: boolean; children: ReactNode }) {
  const heading = titled.use(), [{ who }] = useView(), list = useCameFrom(page ? addressOf(page) : ""), one = page && heading !== p(`page.${page}`) ? heading : null;
  const says = (of: ReactNode, within: ReactNode) => <span><b>{of}</b><small>{within}</small></span>;
  return (
    <div className="cp-bar">
      {page && (inside || who)
        // How a list was narrowed is still so when one comes back to it, and whose page was open is not.
        ? <Link to={addressOf(page) as never} search={((was: object) => ({ ...was, ...list, who: undefined, over: undefined })) as never} className="cp-at">
            <span className="sr">{p("bar.back", { page: p(`page.${page}`) })}</span>
            <ChevronLeft className="i" aria-hidden="true" />{one ? says(one, p(`page.${page}`)) : says(p(`page.${page}`), name)}
          </Link>
        : <p className="cp-at">{says(p(page ? `page.${page}` : "panel"), name)}</p>}
      <button type="button" className="ib" onClick={() => jump.set(true)} aria-label={p("reach.label")}><Search className="i" aria-hidden="true" /></button>
      {children}
    </div>
  );
}
