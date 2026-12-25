import { Link2 } from "lucide-react";
import { addresses, placeOf } from "../conversation/lines";

/** What was said, with each web address in it as the site it leads to and what the address says of the page. `plain` where the words are a button themselves. */
export function Linked({ text, plain }: { text: string; plain?: boolean }) {
  return addresses(text).map((part, i) => {
    if (!part.address) return part.text;
    const { site, page } = placeOf(part.text), shown = <><Link2 className="i" aria-hidden="true" /><span>{site}{page && <span className="soft"> · {page}</span>}</span></>;
    return plain ? <span key={i} className="site">{shown}</span> : <a key={i} className="site" href={part.text} title={part.text} target="_blank" rel="noreferrer noopener">{shown}</a>;
  });
}
