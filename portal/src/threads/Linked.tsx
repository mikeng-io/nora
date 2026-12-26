import { Link2 } from "lucide-react";
import { piecesOf, placeOf } from "../conversation/lines";

/** What was said, with each web address in it as the site it leads to and what the address says of the page, and what was passed on by whose it is. `plain` where the words are a button themselves. */
export function Linked({ text, plain }: { text: string; plain?: boolean }) {
  return piecesOf(text).map((part, i) => {
    const to = part.address ? part.text : part.leads;
    if (to === undefined) return part.text;
    const place = part.address && placeOf(part.text);
    const shown = <><Link2 className="i" aria-hidden="true" /><span>{place ? <>{place.site}{place.page && <span className="soft"> · {place.page}</span>}</> : part.text}</span></>;
    return (
      <span key={i}>
        {plain || !to ? <span className="site">{shown}</span> : <a className="site" href={to} title={to} target="_blank" rel="noreferrer noopener">{shown}</a>}
        {part.caption && ` ${part.caption}`}
      </span>
    );
  });
}
