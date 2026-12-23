import { Link } from "@tanstack/react-router";
import { Play } from "lucide-react";
import type { CSSProperties } from "react";
import { flushSync } from "react-dom";
import { blobUrl } from "../api/pictures";
import { Brand } from "../gate/Brand";
import { listed, t } from "../i18n";
import { Avatars, platformName, useNames } from "../shell/people";
import { clock, writtenDay } from "../time";
import { ratioOf, type Choosing, type Item } from "./data";

export const lasts = (seconds: number) => { const all = Math.max(1, Math.round(seconds)); return `${Math.floor(all / 60)}:${String(all % 60).padStart(2, "0")}`; };
/** Where a picture came from, in a few words. Somebody who can no longer be named is left out of them. */
export const cameFrom = ({ source }: Item, names: ReturnType<typeof useNames>) => (source.poster ? t("pictures.from", { name: names([source.poster]), network: platformName(source.network) }) : t("pictures.on", { network: platformName(source.network) }));
const dayOf = (iso: string) => { const d = new Date(iso); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };

/** Everything a picture is known by, for whoever does not see it. */
export function useDescribed(): (i: Item) => string {
  const names = useNames();
  return (i) => listed([t(i.kind === "video" ? "pictures.video" : "pictures.picture"), cameFrom(i, names), writtenDay(dayOf(i.shared_at)), ...(i.people.length ? [t("pictures.with", { names: names(i.people, true) })] : [])]);
}

const Film = ({ item: { kind, seconds: long } }: { item: Item }) => (kind === "video" ? <span className="film mono" aria-hidden="true"><Play />{long !== null && lasts(long)}</span> : null);

/** Without a small copy a picture lies face down: on its back stands what is known of it. */
function Back({ item: i }: { item: Item }) {
  const names = useNames();
  return (
    <span className="back-of" aria-hidden="true">
      <span className="from"><Brand of={i.source.network} />{i.source.poster && names([i.source.poster])}</span>
      <span><b>{clock(i.shared_at)}</b><Film item={i} /></span>
      <Avatars people={i.people} />
    </span>
  );
}

/** One picture on the wall, with the names of those in it. */
export function Tile({ item: i, search, held = false, take }: { item: Item; search: Choosing; /** Whether it is the one that is taken off the wall or put back, which moves between the two. */ held?: boolean; take?: (id: string) => void }) {
  const names = useNames(), described = useDescribed(), src = i.small && blobUrl(i.small.key);
  return (
    <li className="shot" data-back={!src || undefined} style={{ "--r": ratioOf(i), viewTransitionName: held ? "look" : undefined } as CSSProperties}>
      {src ? <img src={src} alt="" loading="lazy" decoding="async" /> : <Back item={i} />}
      {src && <Film item={i} />}
      {src && i.people.length > 0 && <span className="those" aria-hidden="true">{names(i.people)}</span>}
      <Link to="/pictures" search={{ ...search, open: i.id }} aria-label={described(i)} onClick={() => take && flushSync(() => take(i.id))} viewTransition />
    </li>
  );
}
