import { Ban, Eye, KeyRound, MessageCircle } from "lucide-react";
import type { ReactNode } from "react";
import type { Place, Somebody } from "../api/managed";
import { parts, t } from "../i18n";
import { allows, given, looksAfter, type Given, type Stands, type Who } from "../manage/access";
import { around, GIVEN, keptBy, nameOf, notYet, sum, told } from "../manage/Board";
import { since } from "../manage/Opened";
import { standing, whereIs } from "../manage/there";
import { Avatar, useNames } from "../shell/people";
import { Line } from "./Line";
import { Choice } from "./parts";
import { Title } from "./title";
import { useView } from "./view";
import { p } from "./words";

const EVERY = "every";
/** What is said besides of somebody who was let in to a room. */
const ELSEWHERE = { there: null, not_there: "manage.notThere", unknown: "manage.unsure" } as const;
const Face = ({ of }: { of: Somebody | null }) => (of ? <Avatar person={of} /> : <span className="av none" aria-hidden="true" />);
/** What stands for somebody in a room, by a mark and a word. */
function Stand({ is }: { is: Given }) {
  const Mark = is === "look" ? Eye : allows(is) ? MessageCircle : Ban;
  return <span className={allows(is) ? "st" : "st refused"}><Mark aria-hidden="true" />{t(GIVEN[is])}</span>;
}

/** Everyone in a group on a phone, one below the other, where a board of people against rooms has no width. Each opens to what they may in which room. With a room chosen it is turned round: who was given what there, and below them whoever has nothing there. */
export function Persons({ stands, people, anyone, unit, rooms, places }: { stands: Stands; people: Somebody[]; /** Whether anybody at all has a row too. */ anyone: boolean; unit: Place; rooms: Place[]; places: Place[] }) {
  const names = useNames(), [{ show: at }, show] = useView(), room = rooms.find((r) => r.id === at);
  const row = (member: Somebody | null): { is: Given; row: ReactNode } => {
    const who: Who = member?.id ?? "anyone", keeps = !!member && looksAfter(stands, who, places, unit), own = room && standing(stands, who, places, room), is = own ? given(own) : "none", away = room && member && allows(is) ? ELSEWHERE[whereIs(member, places, room)] : null;
    // Of a room it says whether that was given around it, and whether they are there at all.
    const there = room && own && [since(stands(who, room.id).filter((s) => s.action === "speak" || s.action === "view"), places), ...around(stands, who, places, room), notYet(own), away && t(away)];
    const says = member?.suspended ? t("manage.suspended") : there ? parts(there) : member ? rooms.length > 0 && sum(stands, member, places).short : t("manage.anyoneNote");
    return { is, row: <li key={who}><Line within to={`/panel/people/${encodeURIComponent(who)}`} media={<Face of={member} />} name={member ? names([member]) : t("manage.anyone")} mark={keeps && <KeyRound className="i" role="img" aria-label={t("manage.keeps", { unit: keptBy(stands, who, places, unit) })} />} says={says} value={is !== "none" && <Stand is={is} />} /></li> };
  };
  const all = [...people, ...(anyone ? [null] : [])].map(row), has = all.filter(({ is }) => is !== "none"), list = (some: typeof all) => <ul className="cp-souls">{some.map((x) => x.row)}</ul>;
  return (
    <>
      {rooms.length > 1 && <Choice named label={p("rooms.name")} value={room?.id ?? EVERY} onChoose={(to) => show({ show: to === EVERY ? undefined : to })} items={[{ value: EVERY, label: p("rooms.anyPlatform") }, ...rooms.map((r) => ({ value: r.id, label: told(places, r) }))]} />}
      {!room ? list(all) : <>
        {has.length ? list(has) : <p className="soft">{p("people.noneIn", { room: nameOf(room) })}</p>}
        {has.length < all.length && <><h2>{t("manage.given.none")}</h2>{list(all.filter(({ is }) => is === "none"))}</>}
      </>}
    </>
  );
}

/** One of them, on a page of their own. */
export function Person({ who, member, unit, places, stands, children }: { who: Who; member: Somebody | undefined; unit: Place; places: Place[]; stands: Stands; children: ReactNode }) {
  const names = useNames(), keeps = member && keptBy(stands, who, places, unit);
  return (
    <>
      <div className="cp-top cp-soul"><Face of={member ?? null} /><div><Title>{member ? names([member]) : t("manage.anyone")}</Title><p className="soft">{!member ? t("manage.anyoneNote") : member.suspended ? t("manage.suspended") : keeps ? t("manage.keeps", { unit: keeps }) : nameOf(unit)}</p></div></div>
      {/* What follows has the headings that it has on the board, under this one. */}
      <h2 className="sr">{t("manage.people")}</h2>
      {children}
    </>
  );
}
