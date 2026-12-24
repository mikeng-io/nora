import { Link } from "@tanstack/react-router";
import { Play } from "lucide-react";
import { memo, type CSSProperties } from "react";
import { flushSync } from "react-dom";
import { blobUrl } from "../api/pictures";
import { Brand } from "../gate/Brand";
import { listed, t } from "../i18n";
import { Avatars, platformName, useNames } from "../shell/people";
import { useRoomName } from "../shell/rooms";
import { clock, writtenDay } from "../time";
import { ratioOf, type Choosing, type Item } from "./data";

export const lasts = (seconds: number) => { const all = Math.max(1, Math.round(seconds)); return `${Math.floor(all / 60)}:${String(all % 60).padStart(2, "0")}`; };
/** The post a picture came with. Of any other kind of source this page knows nothing to say. */
export const postOf = ({ source }: Item) => (source.kind === "post" ? source : null);
/** Where a picture came from, in a few words. Somebody who can no longer be named is left out of them. */
export const cameFrom = (i: Item, names: ReturnType<typeof useNames>, roomName: ReturnType<typeof useRoomName>) => { const post = postOf(i), { source } = i; if (source.kind === "direct") return t("pictures.direct"); if (source.kind === "room") return source.room.name ? t("pictures.room", { room: roomName(source.room) }) : t("pictures.someRoom"); return post && (post.posted_by ? t("pictures.from", { name: names([post.posted_by]), network: platformName(post.network) }) : t("pictures.on", { network: platformName(post.network) })); };
const dayOf = (iso: string) => { const d = new Date(iso); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };

/** Everything a picture is known by, for whoever does not see it. */
export function useDescribed(): (i: Item) => string {
  const names = useNames(), roomName = useRoomName();
  return (i) => listed([t(i.kind === "video" ? "pictures.video" : "pictures.picture"), cameFrom(i, names, roomName), writtenDay(dayOf(i.shared_at)), i.people.length > 0 && t("pictures.with", { names: names(i.people, true) })].filter((s) => s !== null && s !== false));
}

const Film = ({ item: { kind, seconds: long } }: { item: Item }) => (kind === "video" ? <span className="film mono" aria-hidden="true"><Play />{long !== null && lasts(long)}</span> : null);

/** Without a small copy a picture lies face down: on its back stands what is known of it. */
export function Back({ item: i }: { item: Item }) {
  const names = useNames(), roomName = useRoomName(), post = postOf(i);
  return (
    <span className="back-of" aria-hidden="true">
      <span className="from">{post && <Brand of={post.network} />}{post ? post.posted_by && names([post.posted_by]) : cameFrom(i, names, roomName)}</span>
      <span><b>{clock(i.shared_at)}</b><Film item={i} /></span>
      <Avatars people={i.people} />
    </span>
  );
}

/** One picture on the wall, with the names of those in it. There may be hundreds, and somebody types beside them. */
export const Tile = memo(function Tile({ item: i, search, held = false, small = false, take }: { item: Item; /** Among a few beside something else, where there is no room for names. */ small?: boolean; search: Choosing; /** Whether it is the one that is taken off the wall or put back, which moves between the two. */ held?: boolean; take?: (id: string) => void }) {
  const names = useNames(), described = useDescribed(), src = i.small && blobUrl(i.small.key);
  return (
    <li className="shot" data-back={!src || undefined} style={{ "--r": ratioOf(i), viewTransitionName: held ? "look" : undefined } as CSSProperties}>
      {src ? <img src={src} alt="" loading="lazy" decoding="async" /> : <Back item={i} />}
      {src && <Film item={i} />}
      {src && !small && i.people.length > 0 && <span className="those" aria-hidden="true">{names(i.people)}</span>}
      <Link to="/pictures" search={{ ...search, open: i.id }} aria-label={described(i)} onClick={() => take && flushSync(() => take(i.id))} viewTransition />
    </li>
  );
});
