import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Check, ChevronLeft, MapPin, MessageCircle } from "lucide-react";
import type { CSSProperties } from "react";
import { refers } from "../api/messages";
import type { ThreadClosed, ThreadDeed, ThreadDetail, ThreadRow } from "../api/client";
import { proposed, type Offer } from "../api/proposed";
import { q } from "../api/queries";
import { CityPicture } from "../circle/CityPicture";
import { AnswerChips, EventPeople, eventTime, useInvite } from "../circle/Events";
import { closed, Missing } from "../cards/OfferChips";
import { askAbout } from "../conversation/state";
import { parts, t, tn, type MessageKey } from "../i18n";
import { useAct } from "../shell/act";
import { Arches } from "../shell/icons";
import { Avatars, useNames } from "../shell/people";
import { age, clock } from "../time";
import { listedThread, threadQuery, titleName } from "./data";
import { useThreadPlaces } from "./places";
import { NotThere, Waiting } from "../shell/states";
import { ReadNotice } from "./ReadNotice";

const step = { "--k": "14px" } as CSSProperties;

/** How a thread, a step or a deed ended, in words; an ending this list does not know is shown as it came. */
const OUTCOME: Record<string, MessageKey> = {
  achieved: "outcome.achieved", dropped: "outcome.dropped", leaked: "outcome.leaked", ceased: "outcome.ceased", unknown: "outcome.unknown",
  answered: "outcome.answered", silent: "outcome.silent", failed: "outcome.failed", cut_off: "outcome.cut_off",
};
const ended = (how: string) => (OUTCOME[how] ? t(OUTCOME[how]) : how);

export function ThreadPage({ id }: { id: string }) {
  const client = useQueryClient();
  const thread = useQuery(threadQuery(id));
  const beside = useQuery(q.threadExtra(id));
  const extra = beside.data?.payload;
  const names = useNames();
  const detail = thread.data?.payload ?? undefined;
  const head = detail ?? listedThread(client, id);
  const missing = thread.data?.outcome === "nothing_found";
  const title = head?.text ?? t("threads.untitled");
  const places = useThreadPlaces(id);
  const invite = useInvite(id);

  return (
    <div className="in wide">
      <Link to="/" className="back" viewTransition>
        <ChevronLeft className="i" aria-hidden="true" />
        {t("threads.title")}
      </Link>
      {missing ? (
        <NotThere>{t("thread.notThere")}</NotThere>
      ) : !head ? (
        // It has no name until it is read.
        <>
          <ReadNotice error={thread.error} what={t("read.thread")} shownAt={thread.data ? thread.dataUpdatedAt : undefined} />
          {thread.isPending && <Waiting what={t("read.thread")} like="page" many={4} />}
        </>
      ) : (
        <>
          <h1 style={{ viewTransitionName: titleName(id) }}>{title}</h1>
          <div className="meta" style={{ margin: "12px 0 28px" }}>
            <Avatars people={head.people} />
            <span>{names(head.people)}</span>
            {head.room && <span className="tag">{head.room.name ?? t("room.unnamed")}</span>}
            {head.state === "settled" && <span className="tag">{t("tag.settled")}</span>}
            {head.ending && <span>{parts([ended(head.ending), head.ended_at && clock(head.ended_at)])}</span>}
            {head.reasoning === "abduced" && <span className="tag">{t("tag.guess")}</span>}
          </div>
          <ReadNotice error={thread.error} what={t("read.thread")} shownAt={thread.data ? thread.dataUpdatedAt : undefined} />
          <ReadNotice error={thread.error ? null : beside.error} what={t("read.extra")} />
          <div className={invite || places.length ? (extra?.offer ? "cols" : "cols first") : "cols one"}>
            {detail && (
              <div>
                <Sections thread={detail} offerId={extra?.offer ?? null} />
                <div className="acts">
                  {refers && <button className="b" onClick={() => askAbout({ kind: "thread", id, label: title })}>
                    <MessageCircle className="i" aria-hidden="true" />
                    {t("thread.askToChange")}
                  </button>}
                  <Link className="b" to="/graph" search={{ tell: id }} viewTransition>
                    <Arches />
                    {t("graph.how")}
                  </Link>
                  {extra?.stoppable && <StopButton threadId={id} stopped={extra.stopped || detail.state === "settled"} />}
                </div>
              </div>
            )}
            {thread.isPending && <Waiting what={t("read.thread")} />}
            {(invite || places.length > 0) && (
              <div className="side">
                {places.length > 0 && (
                  <Link className="scene" to="/circle" search={invite ? { event: id } : { place: places[0]!.id }} viewTransition>
                    <CityPicture points={places.map((p) => p.at)} marks={places.map((p) => ({ key: p.id, at: p.at }))} tilt={places.length === 1} closest={16} margin={32} foot={places.length === 1 ? 32 : 60} />
                    <span><MapPin className="i" aria-hidden="true" />{places.length === 1 ? places[0]!.name : t("frame.openMap")}</span>
                  </Link>
                )}
                {invite && (
                  <section className="blk">
                    <h2>{invite.event.title}</h2>
                    <p className="will-t">{eventTime(invite)}</p>
                    {invite.invited && <AnswerChips event={invite.event} />}
                    <EventPeople event={invite.event} />
                  </section>
                )}
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}

function StopButton({ threadId, stopped }: { threadId: string; stopped: boolean }) {
  const { act, busy, failure } = useAct();
  if (stopped) return <span className="st soft swap"><Check className="i" aria-hidden="true" />{t("thread.stopped")}</span>;
  return (
    <>
      <button className="b" disabled={busy} onClick={() => void act(() => proposed.stop(threadId))}>
        {busy ? t("thread.stopping") : t("thread.stop")}
      </button>
      {failure}
    </>
  );
}

function Sections({ thread, offerId }: { thread: ThreadDetail; offerId: string | null }) {
  return (
    <>
      {thread.rests_on.length > 0 && (
        <section className="blk">
          <h2>{t("thread.restsOn")}</h2>
          <ol className="line">
            {thread.rests_on.map((r) => <Rests key={r.id} row={r} />)}
          </ol>
        </section>
      )}
      {offerId && <OfferBlock offerId={offerId} />}
      <section className="blk">
        <h2>{t("thread.next")}</h2>
        <ol className="line">
          {thread.next.length === 0 && (
            <li style={step}>
              <div className="ev soft swap">{thread.state === "settled" ? t("thread.nothingNow") : t("thread.nothingPlanned")}</div>
            </li>
          )}
          {thread.next.map((n) => (
            <li key={n.id} className={`swap${n.next_delivery_at ? " will" : ""}`} style={step}>
              <div className="ev">
                <div>
                  {n.next_delivery_at && <span className="will-t">{clock(n.next_delivery_at)}</span>}
                  <div>{n.text ?? t("thread.aStep")}</div>
                </div>
              </div>
            </li>
          ))}
        </ol>
      </section>
      {thread.happened.length > 0 && (
        <section className="blk">
          <h2>{t("thread.happened")}</h2>
          <ol className="line">
            {thread.happened.map((h, i) => <Happened key={i} event={h} />)}
          </ol>
        </section>
      )}
    </>
  );
}

function OfferBlock({ offerId }: { offerId: string }) {
  const read = useQuery(q.offer(offerId));
  const { act, busy, failure } = useAct();
  const offer = read.data?.payload;
  if (!offer) return <Missing error={read.error} answered={!!read.data} what={t("read.options")} />;
  return (
    <section className="blk">
      <h2>{offer.question}</h2>
      <div className={offer.options.every((o) => o.place) ? "opts seen" : "opts"}>
        {offer.options.map((o) => (
          <button key={o.id} className="opt" aria-pressed={offer.mine === o.id} disabled={busy || closed(offer)} onClick={() => void act(() => proposed.pick(offer.id, o.id))}>
            {o.place && <CityPicture points={[o.place.at]} marks={[{ key: o.id, at: o.place.at }]} tilt closest={16.2} />}
            <span className="ol">
              <span>
                <b>{o.label}</b>
                <span className="small soft">{o.detail}</span>
              </span>
              <Avatars people={o.picked_by} />
            </span>
          </button>
        ))}
      </div>
      <p className="small soft swap" key={offer.mine ?? "none"} style={{ marginTop: 8 }}>{offerNote(offer)}</p>
      {failure}
    </section>
  );
}

function offerNote(offer: Offer): string {
  const chosen = offer.options.find((o) => o.id === offer.mine);
  if (!chosen) return closed(offer) ? t("offer.closed") : t("offer.whoSees", { room: offer.room });
  return offer.open_until && !closed(offer)
    ? t("offer.picked", { option: chosen.label, time: clock(offer.open_until) })
    : t("offer.pickedClosed", { option: chosen.label });
}

function Rests({ row }: { row: ThreadRow }) {
  const guess = row.part === "guess" || row.reasoning === "abduced";
  const when = row.at ? (guess ? age(row.at) : clock(row.at)) : null;
  const since = row.items_since ? tn("thread.newSince", row.items_since) : null;
  return (
    <li style={step}>
      <div className="ev">
        <div>
          <div className={row.state === "retired" ? "gone" : undefined}>
            {guess && <span className="tag">{t("tag.guess")}</span>} {row.state === "disputed" && <span className="tag">{t("tag.disputed")}</span>} {row.text}
          </div>
          <div className="small soft">{parts([row.by?.name, when, since])}</div>
        </div>
      </div>
    </li>
  );
}

function Happened({ event }: { event: ThreadClosed | ThreadDeed }) {
  const when = event.kind === "deed" ? event.at : event.ended_at;
  const how = event.kind === "deed" ? event.outcome : event.ending;
  const by = event.kind === "closed" ? event.closed_by?.text : null;
  return (
    <li style={step} className="swap">
      <div className="ev">
        <div>
          <div>{event.text ?? t("thread.aStepTaken")}</div>
          <div className="small soft">
            {[how && ended(how), when && clock(when), by, event.kind === "deed" && event.incomplete ? t("thread.incomplete") : null]
              .filter(Boolean)
              .join(" · ")}
          </div>
        </div>
      </div>
    </li>
  );
}
