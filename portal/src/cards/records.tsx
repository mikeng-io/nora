import { useQuery } from "@tanstack/react-query";
import { Link, type LinkProps } from "@tanstack/react-router";
import { ArrowRight, Check, FileText } from "lucide-react";
import type { ReactNode } from "react";
import type { MapPlace } from "../api/proposed";
import { q } from "../api/queries";
import type { CardProps, Props } from "../blocks/blocks";
import { Options } from "../blocks/Compare";
import { letter } from "../blocks/Places";
import { Inside, Near } from "../blocks/shared";
import { CityPicture } from "../circle/CityPicture";
import { useWeek } from "../circle/data";
import { dateOf, dayOf } from "../circle/moment";
import { legAt } from "../circle/movement";
import { knownUntil, whereAt } from "../circle/signal";
import { legName } from "../circle/words";
import { t } from "../i18n";
import { PlaceIcon } from "../circle/parts";
import { Spool } from "../shell/icons";
import { Avatar, useNames } from "../shell/people";
import { threadName } from "../threads/called";
import { threadQuery } from "../threads/data";
import { clock } from "../time";
import { DraftWords } from "./DraftWords";
import { Missing, OfferChips, optionName, useOffer } from "./OfferChips";

type InCard<K> = Extract<CardProps<"Map">, K>;

/** Places the reader may see, side by side on a map. */
export function NamedPlaces({ ids }: InCard<{ ids: unknown }>) {
  const week = useWeek();
  const { error, data } = useQuery(q.mapPlaces);
  if (!data) return <Missing error={error} answered={false} what={t("read.map")} />;
  const places = ids.map(week.placeOf).filter((p): p is MapPlace => !!p);
  if (!places.length) return <Missing error={null} answered what="" />;
  return (
    <>
      <div className="bleed" aria-hidden="true">
        <Near high={144}><CityPicture points={places.map((p) => p.at)} marks={places.map((p, i) => ({ key: p.id, at: p.at, pin: <span className="bk-pin set">{letter(i)}</span> }))} margin={36} /></Near>
      </div>
      <ul className="bk-tags">{places.map((p, i) => <li key={p.id} className="tag"><b>{letter(i)}</b>{p.name}</li>)}</ul>
    </>
  );
}

/** Where people were at one moment. It opens there on the map. */
export function Moment({ at, people }: InCard<{ at: unknown }>) {
  const ms = Date.parse(at);
  const day = dayOf(ms);
  const week = useWeek([day]);
  const { error, data } = useQuery(q.stays(dateOf(day)));
  if (!data) return <Missing error={error} answered={false} what={t("read.map")} />;
  const seen = week.tracks(day).filter((track) => people.includes(track.person.id)).flatMap((track) => {
    const spot = whereAt(track, ms);
    return spot ? [{ track, mark: { key: track.person.id, at: spot, person: track.person } }] : [];
  });
  const until = seen[0] ? Math.min(ms, knownUntil(seen[0].track.person.id)) : 0;
  const leg = seen[0] && legAt(seen[0].track, until);
  if (!leg) return <Missing error={null} answered what="" />;
  return (
    <Link className="bleed moment" to="/circle" search={{ ...(people.length === 1 && { who: people[0] }), at }} viewTransition>
      <Near high={144}><CityPicture points={seen.map((s) => s.mark.at)} marks={seen.map((s) => s.mark)} closest={14.8} /></Near>
      <span className="both">
        <span><b>{legName(week, leg, until)}</b>, {clock(at)}</span>
        <span className="small soft">{t("talk.openMap")}</span>
      </span>
    </Link>
  );
}

/** The exact words for a room, as it will hear them. Nothing is sent until they are approved, and then only these. */
export const Draft = ({ props: { id } }: { props: Props<"Draft"> }) => <DraftWords id={id} />;

type Way = { name: string; mark: ReactNode; to: Pick<LinkProps, "to" | "params" | "search">; /** What became of it since. */ now?: string | false };
/** The way to a record by its own read, so that one which no list holds any more, such as a thread that is over, is still found. */
function useWay(kind: Props<"Open">["kind"], id: string): { way: Way | null | undefined; error: unknown; answered: boolean } {
  const names = useNames(), at = { id };
  const thread = useQuery({ ...threadQuery(id), enabled: kind === "thread" }), paper = useQuery({ ...q.document(id), enabled: kind === "document" });
  const person = useQuery({ ...q.person(id), enabled: kind === "person" }), places = useQuery({ ...q.mapPlaces, enabled: kind === "place" });
  const th = thread.data?.payload, d = paper.data?.payload, p = person.data?.payload, place = places.data?.payload?.items.find((one) => one.id === id);
  const way = {
    thread: th && { name: threadName(th), mark: <Spool />, to: { to: "/threads/$id", params: at }, now: th.state === "settled" && t("card.over") },
    document: d && d.state !== "deleted" && { name: d.title, mark: <FileText className="i" aria-hidden="true" />, to: { to: "/documents/$id", params: at }, now: d.state === "archived" && t("documents.archived") },
    person: p && { name: names([p]), mark: <Avatar person={p} />, to: { to: "/people/$id", params: at } },
    place: place && { name: place.name, mark: <PlaceIcon place={place} />, to: { to: "/circle", search: { place: id } } },
  } satisfies Record<typeof kind, Way | null | undefined | false>;
  const { error, data } = { thread, document: paper, person, place: places }[kind];
  return { way: way[kind] || null, error, answered: !!data };
}

export function Open({ props: { kind, id } }: { props: Props<"Open"> }) {
  const { way, ...read } = useWay(kind, id);
  if (!way) return <Missing {...read} what={t("read.this")} />;
  return (
    <Link className="to" {...way.to} viewTransition>
      <span className="jm">{way.mark}</span>
      <span>{way.name}{way.now && <small className="soft">{way.now}</small>}</span>
      <ArrowRight className="i" aria-hidden="true" />
    </Link>
  );
}

export const Offer = ({ props: { id } }: { props: Props<"Offer"> }) => <OfferChips id={id} />;

/** An offer's options side by side. What can be picked and what it is called come from the offer; what she adds to each is hers. */
export function OfferCompare({ offer: id, options }: CardProps<"Compare">) {
  const { offer, over, busy, missing, foot, pick } = useOffer(id);
  if (!offer) return missing;
  return (
    <>
      <Options
        label={offer.question ?? t("offer.question")}
        of={offer.options.map((o) => {
          const option = o.id, label = optionName(offer, o);
          const hers = options.find((o) => o.id === option);
          const mine = offer.mine === option;
          return {
            facts: [], ...hers, title: label,
            act: <button type="button" className={hers?.best && !offer.mine ? "b pri" : "b"} disabled={over} aria-disabled={busy} aria-pressed={mine} aria-label={t(mine ? "offer.mine" : "offer.takeOne", { option: label })} onClick={() => void pick(option)}>{mine && <Check className="i" aria-hidden="true" />}{t(mine ? "offer.yours" : "offer.take")}</button>,
          };
        })}
      />
      {foot}
    </>
  );
}

export function Card({ props: { title, description }, children }: { props: Props<"Card">; children?: ReactNode }) {
  return (
    <div className="card">
      {title && <b>{title}</b>}
      {description && <p className="small soft">{description}</p>}
      <Inside value={true}>{children}</Inside>
    </div>
  );
}
