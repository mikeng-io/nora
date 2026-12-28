import { Link } from "@tanstack/react-router";
import { ChevronRight } from "lucide-react";
import type { ReactNode } from "react";
import { Item, ItemActions, ItemContent, ItemDescription, ItemMedia, ItemTitle } from "@portal/ui/item";

type Leads = { /** Where it leads. */ to: string } | { /** Opens what it is of, from below. */ onOpen: () => void };
/** One row of a list on a phone: what it is at the left and what it comes to at the right, and pressed anywhere it opens. `children` are what is pressed by itself in it, such as a switch. */
export function Line({ name, id, mark, media, says, value, children, ...leads }: Leads & { name: ReactNode; /** Of its name, for what is called after it. */ id?: string; mark?: ReactNode; media?: ReactNode; says?: ReactNode; value?: ReactNode; children?: ReactNode }) {
  return (
    <Item className="cp-entry">
      {media && <ItemMedia>{media}</ItemMedia>}
      <ItemContent>
        <ItemTitle>{"to" in leads ? <Link to={leads.to as never} search={true as never} className="cp-over" id={id}>{name}</Link> : <button type="button" className="cp-over" id={id} aria-haspopup="dialog" onClick={leads.onOpen}>{name}</button>}{mark}</ItemTitle>
        {says && <ItemDescription>{says}</ItemDescription>}
      </ItemContent>
      <ItemActions>{value && <span className="cp-worth">{value}</span>}{children}<ChevronRight className="i" aria-hidden="true" /></ItemActions>
    </Item>
  );
}
