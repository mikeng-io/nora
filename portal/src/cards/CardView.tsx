import { nestedToFlat } from "@json-render/core";
import { defineRegistry, JSONUIProvider, Renderer } from "@json-render/react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight, Check, CircleAlert, Clock } from "lucide-react";
import type { ReactNode } from "react";
import type { z } from "zod";
import { proposed, type MapPlace } from "../api/proposed";
import { q } from "../api/queries";
import { CityPicture } from "../circle/CityPicture";
import { useWeek } from "../circle/data";
import { dayOf } from "../circle/moment";
import { legAt } from "../circle/movement";
import { knownUntil, whereAt } from "../circle/signal";
import { legName } from "../circle/words";
import { parts } from "../documents/parts";
import { listed, t } from "../i18n";
import { useAct } from "../shell/act";
import { useRecord } from "../shell/records";
import { clock } from "../time";
import { catalog, parseCard, type records } from "./card";
import { Missing, OfferChips } from "./OfferChips";

type Named<N extends keyof typeof records> = { props: z.infer<(typeof records)[N]["props"]> };

function Places({ props: { ids } }: Named<"Places">) {
  const week = useWeek();
  const { error } = useQuery(q.week);
  if (!week) return <Missing error={error} answered={false} what={t("read.map")} />;
  const places = ids.map(week.placeOf).filter((p): p is MapPlace => !!p);
  if (!places.length) return <Missing error={null} answered what="" />;
  return (
    <div className="bleed" role="img" aria-label={listed(places.map((p) => p.name))}>
      <CityPicture points={places.map((p) => p.at)} marks={places.map((p) => ({ key: p.id, at: p.at }))} margin={36} />
    </div>
  );
}

/** Where people were at one moment. It opens there on the map. */
function Moment({ props: { at, people } }: Named<"Moment">) {
  const week = useWeek();
  const { error } = useQuery(q.week);
  if (!week) return <Missing error={error} answered={false} what={t("read.map")} />;
  const ms = Date.parse(at);
  const seen = week.tracks(dayOf(ms)).filter((track) => people.includes(track.person.id)).flatMap((track) => {
    const spot = whereAt(track, ms);
    return spot ? [{ track, mark: { key: track.person.id, at: spot, person: track.person } }] : [];
  });
  const until = seen[0] ? Math.min(ms, knownUntil(seen[0].track.person.id)) : 0;
  const leg = seen[0] && legAt(seen[0].track, until);
  if (!leg) return <Missing error={null} answered what="" />;
  return (
    <Link className="bleed moment" to="/circle" search={{ ...(people.length === 1 && { who: people[0] }), at }} viewTransition>
      <CityPicture points={seen.map((s) => s.mark.at)} marks={seen.map((s) => s.mark)} closest={14.8} />
      <span className="both">
        <span><b>{legName(week, leg, until)}</b>, {clock(at)}</span>
        <span className="small soft">{t("talk.openMap")}</span>
      </span>
    </Link>
  );
}

const ENDED = { sent: Check, lapsed: Clock, refused: CircleAlert };

/** The exact words for a room. Nothing is sent until they are approved, and then only these. */
function Draft({ props: { id } }: Named<"Draft">) {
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

function Open({ props: { kind, id } }: Named<"Open">) {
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

const Offer = ({ props: { id } }: Named<"Offer">) => <OfferChips offerId={id} />;
function Card({ props, children }: { props: { title?: string; description?: string }; children?: ReactNode }) {
  return (
    <div className="card">
      {props.title && <b>{props.title}</b>}
      {props.description && <p className="small soft">{props.description}</p>}
      {children}
    </div>
  );
}

const { registry } = defineRegistry(catalog, { components: { ...parts, Card, Places, Moment, Offer, Draft, Open } as never });

/** The part of Nora's message a person can use. One the catalogue refuses is left out; her words say it all. */
export function CardView({ card }: { card: unknown }) {
  const read = parseCard(card);
  if (!read) return null;
  return (
    <JSONUIProvider registry={registry}>
      <Renderer spec={nestedToFlat(read.root as unknown as Record<string, unknown>)} registry={registry} />
    </JSONUIProvider>
  );
}
