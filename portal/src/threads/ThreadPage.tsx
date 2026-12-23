import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Check, ChevronLeft, MapPin, MessageCircle } from "lucide-react";
import { useEffect, useRef, useState, type CSSProperties } from "react";
import { askable } from "../api/messages";
import type { ThreadClosed, ThreadDeed, ThreadDetail, ThreadRow } from "../api/client";
import { proposed } from "../api/proposed";
import { q } from "../api/queries";
import { CityPicture } from "../circle/CityPicture";
import { AnswerChips, EventPeople, eventTime, useInvite } from "../circle/Events";
import { useOffer } from "../cards/OfferChips";
import { askAbout } from "../conversation/state";
import { parts, t, tn, type MessageKey } from "../i18n";
import { useNow } from "../now";
import { useAct } from "../shell/act";
import { Arches } from "../shell/icons";
import { Avatars, useNames } from "../shell/people";
import { age, clock } from "../time";
import { anchorOf, inTime, listedThread, stepsOf, threadQuery, titleName } from "./data";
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
  const extra = useQuery(q.threadExtra(id)).data?.payload;
  const names = useNames();
  const detail = thread.data?.payload ?? undefined;
  const head = detail ?? listedThread(client, id);
  const missing = thread.data?.outcome === "nothing_found";
  const title = head?.text ?? t("threads.untitled");
  const places = useThreadPlaces(id);
  const invite = useInvite(id);
  /** Nora said that it is stopped, so that stands even before the thread is read again. */
  const [stopped, setStopped] = useState(false);
  const end = useRef<HTMLSpanElement>(null);
  useEffect(() => { if (stopped) end.current?.focus(); }, [stopped]);
  const over = stopped || head?.state === "settled";
  const anchor = detail && anchorOf(detail);
  const asks = !!head && askable.thread(head) && !over, stops = !!extra?.stoppable && !over;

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
            {head.reasoning === "abduced" && <span className="tag">{t("tag.guess")}</span>}
            {head.kind === "situation" && !over && <span>{aged(head)}</span>}
            <span ref={end} role="status" tabIndex={-1}>
              {head.ending ? parts([ended(head.ending), head.ended_at && clock(head.ended_at)]) : stopped ? t("outcome.dropped") : over && t("tag.settled")}
            </span>
          </div>
          <ReadNotice error={thread.error} what={t("read.thread")} shownAt={thread.data ? thread.dataUpdatedAt : undefined} />
          <div className={invite || places.length ? (extra?.offer ? "cols" : "cols first") : "cols one"}>
            {detail && (
              <div className="matter">
                <Sections thread={detail} offerId={extra?.offer ?? null} />
                {thread.data?.from.complete === false && <p className="small soft">{t("read.partly")}</p>}
                {(asks || anchor || stops) && <div className="acts">
                  {asks && <button className="b" onClick={() => askAbout({ kind: "thread", id, label: title })}>
                    <MessageCircle className="i" aria-hidden="true" />
                    {t("circle.askThis")}
                  </button>}
                  {anchor && <Link className="b" to="/graph" search={{ tell: anchor }} viewTransition>
                    <Arches />
                    {t("graph.how")}
                  </Link>}
                  {stops && <Stop id={id} done={() => setStopped(true)} />}
                </div>}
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

/** How old what Nora believes is, and how much was said since. */
const aged = ({ asserted_at, items_since }: Pick<ThreadDetail, "asserted_at" | "items_since">) => parts([asserted_at && age(asserted_at), !!items_since && tn("thread.newSince", items_since)]);

/** Stopping cannot be undone, so it says what it does and is pressed once more. */
function Stop({ id, done }: { id: string; done: () => void }) {
  const client = useQueryClient();
  const [asked, setAsked] = useState<boolean | null>(null);
  const { act, busy, failure } = useAct();
  const stop = async () => {
    if (busy || !(await act(() => proposed.stop(id)))) return;
    done();
    for (const key of ["thread", "threads", "graph"]) void client.invalidateQueries({ queryKey: [key] });
  };
  if (!asked) return <button className="b" autoFocus={asked === false} onClick={() => setAsked(true)}>{t("thread.stop")}</button>;
  return (
    <div className="leave swap">
      <p className="small" id="stop-note">{t("thread.stopNote")}</p>
      <div>
        <button className="b sm" autoFocus aria-describedby="stop-note" aria-disabled={busy} onClick={() => { if (!busy) setAsked(false); }}>{t("thread.keep")}</button>
        <button className="b bad sm" aria-disabled={busy} onClick={() => void stop()}>{t(busy ? "thread.stopping" : "thread.stop")}</button>
      </div>
      {failure}
    </div>
  );
}

function Sections({ thread, offerId }: { thread: ThreadDetail; offerId: string | null }) {
  const steps = stepsOf(thread, useNow());
  return (
    <>
      {thread.rests_on.length > 0 && (
        <section className={steps.length ? "blk rests" : "blk"}>
          <h2>{t("thread.restsOn")}</h2>
          <ol className="line">
            {inTime(thread.rests_on, (r) => r.at).map((r) => <Rests key={r.id} row={r} />)}
          </ol>
        </section>
      )}
      {offerId && <OfferBlock offerId={offerId} />}
      {(steps.length > 0 || thread.state === "open") && <section className="blk comes">
        <h2>{t("thread.next")}</h2>
        <ol className="line">
          {steps.length === 0 && (
            <li style={step}>
              <div className="ev soft swap">{t("thread.nothingPlanned")}</div>
            </li>
          )}
          {steps.map((s) => (
            <li key={s.id} className={`swap${s.at ? " will" : ""}`} style={step}>
              <div className="ev">
                <div>
                  {s.at && <span className="will-t">{clock(s.at)}</span>}
                  <div>{s.own ? t("threads.nextStep") : s.text ?? t("thread.aStep")}</div>
                </div>
              </div>
            </li>
          ))}
        </ol>
      </section>}
      {thread.happened.length > 0 && (
        <section className="blk">
          <h2>{t("thread.happened")}</h2>
          <ol className="line">
            {inTime(thread.happened, happenedAt).map((h, i) => <Happened key={i} event={h} />)}
          </ol>
        </section>
      )}
    </>
  );
}

function OfferBlock({ offerId }: { offerId: string }) {
  const { offer, over, busy, missing, foot, pick } = useOffer(offerId);
  if (!offer) return missing;
  return (
    <section className="blk">
      <h2>{offer.question}</h2>
      <div className={offer.options.every((o) => o.place) ? "opts seen" : "opts"}>
        {offer.options.map((o) => (
          <button key={o.id} className="opt" aria-pressed={offer.mine === o.id} disabled={over} aria-disabled={busy} onClick={() => void pick(o.id)}>
            {o.place && <CityPicture points={[o.place.at]} marks={[{ key: o.id, at: o.place.at }]} tilt closest={16.2} />}
            <span className="ol">
              <span>
                <b>{offer.mine === o.id && <Check className="i" aria-hidden="true" />}{o.label}</b>
                <span className="small soft">{o.detail}</span>
              </span>
              <Avatars people={o.picked_by} />
            </span>
          </button>
        ))}
      </div>
      {foot}
    </section>
  );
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

const happenedAt = (event: ThreadClosed | ThreadDeed) => (event.kind === "deed" ? event.at : event.ended_at);
function Happened({ event }: { event: ThreadClosed | ThreadDeed }) {
  const when = happenedAt(event);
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
