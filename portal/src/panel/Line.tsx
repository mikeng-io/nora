import { Link } from "@tanstack/react-router";
import { ChevronRight } from "lucide-react";
import type { ReactNode } from "react";
import { Item, ItemActions, ItemContent, ItemDescription, ItemMedia, ItemTitle } from "@portal/ui/item";
import { has } from "./basics";
import { useOnward } from "./view";

type Leads = { /** Where it leads. */ to: string; hash?: string; /** Whether that page is of what is chosen on this one, such as the group. */ within?: boolean } | { /** Opens what it is of, from below. */ onOpen: () => void } | { /** Of what there is no more to tell. */ to?: undefined; onOpen?: undefined };
/** One row of a list on a phone: what it is at the left and what it comes to at the right, and pressed anywhere it opens. `children` are what is pressed by itself in it, such as a switch. */
export function Line({ name, id, mark, media, says, value, children, ...leads }: Leads & { name: ReactNode; /** Of its name, for what is called after it. */ id?: string; mark?: ReactNode; media?: ReactNode; says?: ReactNode; value?: ReactNode; children?: ReactNode }) {
  const at = "to" in leads && leads.to, opens = "onOpen" in leads && leads.onOpen, onward = useOnward();
  return (
    <Item className="cp-entry">
      {media && <ItemMedia>{media}</ItemMedia>}
      <ItemContent>
        <ItemTitle>{at ? <Link to={at as never} {...onward} {...("within" in leads && leads.within && { search: true as never })} {...("hash" in leads && { hash: leads.hash })} className="cp-over" id={id}>{name}</Link> : opens ? <button type="button" className="cp-over" id={id} aria-haspopup="dialog" onClick={opens}>{name}</button> : <span id={id}>{name}</span>}{mark}</ItemTitle>
        {has(says) && <ItemDescription>{says}</ItemDescription>}
      </ItemContent>
      {(has(value) || children || at || opens) && <ItemActions>{has(value) && <span className="cp-worth">{value}</span>}{children}{(at || opens) && <ChevronRight className="i" aria-hidden="true" />}</ItemActions>}
    </Item>
  );
}

/** Such rows as one list, below what they are. */
export const Lines = ({ title, label, note, children }: { title?: ReactNode; /** What they are, where no title says it. */ label?: string | undefined; note?: ReactNode; children: ReactNode }) => <section className="cp-part">{title && <h2>{title}</h2>}{note && <p className="small soft">{note}</p>}<ul className="cp-lines" aria-label={label}>{children}</ul></section>;
/** What a row says that needs somebody: how it is on a line of its own, and then why, for which there is no width beside it. */
export const Wants = ({ is, children }: { is: ReactNode; children: ReactNode }) => <><span className="cp-wants">{is}</span>{children}</>;
