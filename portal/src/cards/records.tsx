import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight, Check, CircleAlert, Clock } from "lucide-react";
import type { ReactNode } from "react";
import { proposed, type MapPlace } from "../api/proposed";
import { q } from "../api/queries";
import type { CardProps, Props } from "../blocks/blocks";
import { Options } from "../blocks/Compare";
import { letter } from "../blocks/Places";
import { Inside, Near } from "../blocks/shared";
import { CityPicture } from "../circle/CityPicture";
import { useWeek } from "../circle/data";
import { dateOf, dayOf } from "../circle/moment";
import { legAt } from "../circle/movement";
import { knownUntil, lived, whereAt } from "../circle/signal";
import { legName } from "../circle/words";
import { t } from "../i18n";
import { useAct } from "../shell/act";
import { useRecord } from "../shell/records";
import { clock } from "../time";
import { Missing, OfferChips, useOffer } from "./OfferChips";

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
  const week = useWeek(day);
  const { error, data } = useQuery(q.stays(dateOf(day)));
  if (!data) return <Missing error={error} answered={false} what={t("read.map")} />;
  const seen = week.tracks(day).filter((track) => people.includes(track.person.id)).flatMap((track) => {
    const spot = whereAt(track, ms);
    return spot ? [{ track, mark: { key: track.person.id, at: spot, person: track.person } }] : [];
  });
  const until = seen[0] ? Math.min(ms, knownUntil(seen[0].track.person.id)) : 0;
  const leg = seen[0] && legAt(lived(seen[0].track), until);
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

const ENDED = { sent: Check, lapsed: Clock, refused: CircleAlert };

/** The exact words for a room. Nothing is sent until they are approved, and then only these. */
export function Draft({ props: { id } }: { props: Props<"Draft"> }) {
  const read = useQuery(q.draft(id));
  const { act, busy, failure } = useAct();
  const draft = read.data?.payload;
  if (!draft) return <Missing error={read.error} answered={!!read.data} what={t("read.words")} />;
  const Ended = draft.state === "waiting" ? null : ENDED[draft.state];
  return (
    <>
      <p className="small soft">{t("talk.draftTo", { room: draft.room })}</p>
      <blockquote>{draft.text}</blockquote>
      {Ended ? (
        <p className={`st swap ${draft.state}`}><Ended className="i" aria-hidden="true" />{t(`draft.${draft.state as keyof typeof ENDED}`, { room: draft.room })}</p>
      ) : (
        <button type="button" className="b pri" disabled={busy} onClick={() => void act(() => proposed.approveDraft(id))}>
          {t(busy ? "talk.sending" : "talk.draftSend")}
        </button>
      )}
      {failure}
    </>
  );
}

export function Open({ props: { kind, id } }: { props: Props<"Open"> }) {
  const { record, ...read } = useRecord(kind, id);
  if (!record) return <Missing {...read} what={t("read.this")} />;
  return (
    <Link className="to" {...record.to} viewTransition>
      <span className="jm">{record.mark}</span>
      <span>{record.name}</span>
      <ArrowRight className="i" aria-hidden="true" />
    </Link>
  );
}

export const Offer = ({ props: { id } }: { props: Props<"Offer"> }) => <OfferChips offerId={id} />;

/** An offer's options side by side. What can be picked and what it is called come from the offer; what she adds to each is hers. */
export function OfferCompare({ offer: id, options }: CardProps<"Compare">) {
  const { offer, over, busy, missing, foot, pick } = useOffer(id);
  if (!offer) return missing;
  return (
    <>
      <Options
        label={offer.question}
        of={offer.options.map(({ id: option, label, detail }) => {
          const hers = options.find((o) => o.id === option);
          const mine = offer.mine === option;
          return {
            facts: [], ...hers, title: label, says: detail,
            act: <button type="button" className={hers?.best && !offer.mine ? "b pri" : "b"} disabled={over || busy} aria-pressed={mine} aria-label={t(mine ? "offer.mine" : "offer.takeOne", { option: label })} onClick={() => pick(option)}>{mine && <Check className="i" aria-hidden="true" />}{t(mine ? "offer.yours" : "offer.take")}</button>,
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
