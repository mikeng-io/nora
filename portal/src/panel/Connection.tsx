import { ArrowRight, Check, TriangleAlert } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Button } from "@portal/ui/button";
import type { Connecting, Connection as Way, Lack } from "../api/panel";
import { LinkAgain } from "../manage/LinkAgain";
import { nowMs } from "../now";
import { sentences } from "../status/words";
import { Held } from "../threads/ReadNotice";
import { age, calendarDay, clock } from "../time";
import { settle } from "../you/keyboard";
import { useChange } from "./change";
import { answers, useConnections } from "./connected";
import { Elsewhere, Give, Making, type Own } from "./ConnectionFlows";
import { atHost, givenAs, knownKind, MarkOf, nameOfWay, purposeOf, sinceAs, whyOut, yetOf } from "./Connections";
import { PanelLink, panelLink, PanelNavigate } from "./link";
import { Facts, Head, needs, Stands, ToService } from "./parts";
import { Act, Sure } from "./Sure";
import { Title } from "./title";
import { WayBack } from "./WayBack";
import { addressOfWay, slugOfWay } from "./wayAddress";
import { p } from "./words";

/** One connection at its own address: how it stands, and whatever can be done with it. */
export function Connection({ told, id }: { told: Parameters<typeof useConnections>[0]; id: string }) {
  const read = useConnections(told), way = read.items.find((c) => slugOfWay(c.id) === id);
  if (way) return <One key={id} way={way} all={read.items} everything={told.everything} others={read.others} />;
  // Her own name for one was its address once, and a provider's way back after a sign-in may still use it.
  if (read.items.some((c) => c.id === id)) return <PanelNavigate to={addressOfWay(id)} search={true} hash={true} state={true} replace viewTransition={false} />;
  return <><Back /><Head title={p("page.connections")} /><Held read={read} what={p("read.connections")} many={3}>{() => <p className="soft">{p("con.unknown")}</p>}</Held></>;
}
const Back = () => <WayBack to="connections" />;

function One({ way, all, ...asks }: { way: Way; all: Way[] } & Asks) {
  const { kind, account, since, last_written_at: last } = way;
  const so = sinceAs(way), facts: [string, ReactNode][] = [
    [p(so === "other" ? "ways.since" : `con.sinceName.${so}`), since && clock(since)], [p("ways.account"), account ?? (way.bound ? p("con.bound") : null)], [p(way.asks[0] === "token" ? "con.token" : "ways.key"), givenAs(way)], [p("ways.wrote"), kind === "chat" && last && age(last)],
  ];
  return (
    <>
      <Back />
      <div className="cp-top"><span className="tile"><MarkOf {...way} /></span><div><Title>{nameOfWay(way)}</Title><p className="soft">{purposeOf(way)}</p></div><Stands way={way} /></div>
      <div className="cp-one-way">
        <Connect way={way} all={all} {...asks} />
        {facts.some(([, is]) => is) && <aside><h2>{p("con.now")}</h2><Facts all={facts} />{kind === "chat" && last && <p className="small soft">{p("ways.private")}</p>}</aside>}
      </div>
    </>
  );
}

/** Of who asks: whether they hold every management action, which a first account asks for, and whether her accounts and keys are somebody else's to look after. */
type Asks = { everything: boolean; others?: boolean };
/** What the page of a chat that no longer lets her in begins with: what happened and when, then the one reason that every page gives, which says what comes of it and what mends it. */
function letGo(way: Way, others: boolean) {
  const { since } = way, name = nameOfWay(way), happened = since ? p(calendarDay(Date.parse(since)) === calendarDay(nowMs()) ? "con.out.today" : "con.out.then", { name, when: clock(since) }) : p("con.out", { name });
  return sentences([happened, whyOut(way), !others && atHost(way)]);
}

/** Makes one, follows how that goes, and does whatever else can be done with it. */
export function Connect({ way, all, everything, others = false }: { way: Way; all: Way[] } & Asks) {
  const { offers, state, at_host: held, kind, lacks = [] } = way, name = nameOfWay(way);
  const [own, setOwn] = useState<Own | null>(null), [giving, setGiving] = useState(false), [said, setSaid] = useState<Connecting | null>(null), [seen, setSeen] = useState<string | null>(null), /* The last one that ended here. The list may tell of it for a moment longer. */ [past, setPast] = useState<string | null>(null), trying = own?.id ?? seen;
  // One that somebody else began is followed to its end as well, though it is gone from the list by then.
  if (!own && way.trying && way.trying !== seen && way.trying !== past) setSeen(way.trying);
  const gives = offers.find((o) => o === "connect" || o === "replace"), wants = state === "not_set_up" || needs(state), behind = !!past && way.trying === past, /* Somebody else tries something, and these can do nothing with it. */ apart = way.being_tried && !way.trying && !trying, begins = !trying && gives && (wants || giving), /* By the route that links a phone she had before, until any can be linked here. */ again = !trying && offers.includes("relink") && !gives, first = again && state === "not_set_up";
  const why = state !== "waiting" && (kind === "chat" && state === "needs_you" ? letGo(way, others) : whyOut(way));
  const ended = (how: Connecting | null) => { if (how) did.current = true; setPast(trying); setSaid(how); setOwn(null); setSeen(null); setGiving(!!how && how.outcome !== "complete"); };
  const begun = (one: Own) => { did.current = true; setSaid(null); setOwn(one); };
  // What was pressed may be gone once it is done. The keyboard then goes on where that stood.
  const main = useRef<HTMLDivElement>(null), did = useRef(false);
  useEffect(() => { if (did.current && !own) settle(main.current); }, [state, said, own]);
  return (
    <div ref={main} tabIndex={-1}>
      {said && <Ended how={said} way={way} />}
      {why && !trying && !said && <p className="note bad"><span>{why}</span></p>}
      {(state === "yet" || state === "unwatched") && !trying && <p className="note"><span>{p(state === "yet" ? yetOf(way) : "con.unwatched")}</span></p>}
      {state === "unused" && !trying && <p className="note"><span>{p("con.unused")} <PanelLink className="cp-go" to={panelLink("behaviour", kind === "models" ? "model-provider" : "search-service")}>{p("con.choose")}<ArrowRight className="i" aria-hidden="true" /></PanelLink></span></p>}
      {apart && <p className="note" role="status"><span>{p("con.tried", { name })}</span></p>}
      {trying && <Making key={trying} id={trying} own={own} way={way} onEnd={ended} />}
      {begins && (way.way === "paste" ? <Give way={way} onBegun={begun} onSaid={setSaid} onLeave={wants ? undefined : () => setGiving(false)} /> : <Elsewhere way={way} onBegun={begun} onSaid={setSaid} onLeave={wants ? undefined : () => setGiving(false)} />)}
      {first && <div className="cp-give"><h2>{p("con.give", { name })}</h2><p>{p("con.scanNote", { name })}</p><p className="note"><span>{p("con.first")}</span></p></div>}
      {!trying && !gives && <LinkAgain out={again} first={first ? p("con.scanGo") : undefined} />}
      {!begins && !trying && <Does way={way} all={all} onDo={() => { did.current = true; setSaid(null); }} onReplace={gives === "replace" ? () => { setSaid(null); setGiving(true); } : undefined} />}
      {!offers.length && !trying && !behind && !apart && !again && <p className="soft">{p(others ? "ways.others" : held && way.way !== "scan" ? "con.heldAtHost" : wants && way.way !== "host" && kind === "chat" && !way.bound && !everything ? "con.everyAction" : "con.doneAtHost")}</p>}
      {lacks.length > 0 && state === "connected" && <Lacking lacks={lacks} name={name} />}
    </div>
  );
}

const stops = (way: Way) => (answers(way) ? p("con.stops.talking") : p(`con.stops.${knownKind(way.kind) ? way.kind : "other"}`, { name: nameOfWay(way) }));

/** What can be done with one that is there. What ends something is asked once more, with what stops, what stays and what it takes to come back. */
function Does({ way, all, onDo, onReplace }: { way: Way; all: Way[]; onDo: () => void; onReplace: (() => void) | undefined }) {
  const { offers, revision, id } = way, name = nameOfWay(way), told = way.asks[0] === "token" ? "token" : "key", last = way.kind === "chat" && !all.some((c) => c.kind === "chat" && c.id !== id && c.state === "connected");
  const { ask, busy, says } = useChange(({ reason }) => p(`con.why.${reason as "failed"}`, { name }));
  const to = (kind: "pause_connection" | "resume_connection" | "disconnect") => { onDo(); return ask({ kind, subject: id, revision }); };
  const back = p(way.way === "scan" ? "con.back.scan" : way.way === "sign_in" ? "con.back.sign_in" : `con.back.${told}`, { name });
  return (
    <>
      {(onReplace || offers.some((o) => o === "resume" || o === "pause" || o === "disconnect")) && <ul className="cp-acts">
        {offers.includes("resume") && <Act name={p("con.do.resume")} note={p("con.do.resumeNote")}><Button disabled={busy} onClick={() => void to("resume_connection")}>{p("con.do.resumeGo")}</Button></Act>}
        {onReplace && <Act name={p(way.way === "scan" || way.way === "sign_in" ? "con.again" : `con.do.replace.${told}`)} note={p("con.do.replaceNote")}><Button variant="outline" disabled={busy} onClick={onReplace}>{p(way.way === "scan" || way.way === "sign_in" ? "con.again" : "con.do.replaceGo")}</Button></Act>}
        {offers.includes("pause") && <Act name={p("con.do.pause")} note={p("con.do.pauseNote")}><Sure name={p("con.do.pauseGo")} busy={busy} title={p("con.sure.pause", { name })} go={p("con.do.pauseGo")} onSure={() => void to("pause_connection")} all={[[p("con.sure.stops"), sentences([stops(way), last && p("con.sure.last")])], [p("con.sure.stays"), p("con.sure.paused")]]} /></Act>}
        {offers.includes("disconnect") && <Act name={p("con.do.end")} note={p("con.do.endNote")}><Sure bad name={p("con.do.endGo")} busy={busy} title={p("con.sure.end", { name })} go={p("con.do.endGo")} onSure={() => void to("disconnect")} all={[[p("con.sure.stops"), sentences([stops(way), last && p("con.sure.last")])], [p("con.sure.stays"), p(way.kind === "chat" ? "con.sure.keptChat" : "con.sure.kept")], [p("con.sure.back"), back]]} /></Act>}
      </ul>}
      {says}
    </>
  );
}

/** How it ended. */
function Ended({ how: { outcome, reason, account }, way }: { how: Connecting; way: Way }) {
  const name = nameOfWay(way), well = outcome === "complete", kept = !well && way.state === "connected" && !!way.credential, untried = way.kind === "models" && !way.used;
  return (
    <p className={well ? "note good" : "note bad"} role={well ? "status" : "alert"}>
      {well ? <Check className="i" aria-hidden="true" /> : <TriangleAlert className="i" aria-hidden="true" />}
      <span>{sentences([well ? p(account && (way.kind === "chat" || way.kind === "posts") ? "con.worksAs" : untried ? "con.notRefused" : way.used ? "con.works" : "con.worksUnused", { name, account: account ?? "" }) : p(reason === "other_account" && account ? "con.why.other_named" : `con.why.${reason ?? "failed"}`, { name, account: account ?? "" }), kept && p("con.keptOn")])}</span>
    </p>
  );
}

/** What the service must still allow, which only somebody at the service can. */
const Lacking = ({ lacks, name }: { lacks: Lack[]; name: string }) => (
  <section className="blk">
    <h2>{p("con.lacks", { name })}</h2>
    <ul className="cp-acts">{lacks.map(({ what, url }) => <Act key={what} name={p(`con.lacks.${what}`)} note={p(`con.lacks.${what}Note`, { name })}>{url && <ToService address={url}>{p(what === "invite" ? "con.lacks.inviteGo" : "con.lacks.go", { name })}</ToService>}</Act>)}</ul>
  </section>
);
