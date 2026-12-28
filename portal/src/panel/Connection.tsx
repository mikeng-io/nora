import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, Navigate } from "@tanstack/react-router";
import { ArrowRight, ArrowUpRight, Check, Eye, EyeOff, LoaderCircle, TriangleAlert } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupInput } from "@portal/ui/input-group";
import { begin, lookAt, type Begins } from "../api/change";
import { SignedOut } from "../api/client";
import { VALUE, type Connecting, type Connection as Way, type Lack } from "../api/panel";
import { leaving } from "../gate/Provider";
import { Code, LinkAgain } from "../manage/LinkAgain";
import { makeKey, openCode } from "../manage/sealed";
import { useOnlyHere } from "../shell/onlyHere";
import { secure } from "../shell/secure";
import { withProof } from "../shell/proof";
import { sentences } from "../status/words";
import { Held } from "../threads/ReadNotice";
import { nowMs } from "../now";
import { age, calendarDay, clock } from "../time";
import { settle, useActHere } from "../you/keyboard";
import { useChange } from "./change";
import { answers, useConnections } from "./connected";
import { atHost, givenAs, knownKind, MarkOf, nameOfWay, purposeOf, sinceAs, whyOut, yetOf } from "./Connections";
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
  if (read.items.some((c) => c.id === id)) return <Navigate to={addressOfWay(id) as never} search={true as never} hash={true} state={true} replace viewTransition={false} />;
  return <><Back /><Head title={p("page.connections")} /><Held read={read} what={p("read.connections")} many={3}>{() => <p className="soft">{p("con.unknown")}</p>}</Held></>;
}
const Back = () => <WayBack to="connections" />;

/** One that this page asked for. `key`: what opens its code, held by this page alone. */
type Own = { id: string; key?: CryptoKey; /** Where she would have somebody sign in, which no browser should open. */ unsafe?: string };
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
/** What the page of a chat that no longer lets her in begins with: what happened and when, what comes of it, and what mends it. */
function letGo(way: Way, mends: "again" | "host" | Way["way"]) {
  const { since } = way, name = nameOfWay(way), happened = since ? p(calendarDay(Date.parse(since)) === calendarDay(nowMs()) ? "con.out.today" : "con.out.then", { name, when: clock(since) }) : p("con.out", { name });
  return sentences([happened, p(`con.out.until.${mends}`, { name })]);
}

/** Makes one, follows how that goes, and does whatever else can be done with it. */
export function Connect({ way, all, everything, others = false }: { way: Way; all: Way[] } & Asks) {
  const { offers, state, at_host: held, kind, lacks = [] } = way, name = nameOfWay(way);
  const [own, setOwn] = useState<Own | null>(null), [giving, setGiving] = useState(false), [said, setSaid] = useState<Connecting | null>(null), [seen, setSeen] = useState<string | null>(null), /* The last one that ended here. The list may tell of it for a moment longer. */ [past, setPast] = useState<string | null>(null), trying = own?.id ?? seen;
  // One that somebody else began is followed to its end as well, though it is gone from the list by then.
  if (!own && way.trying && way.trying !== seen && way.trying !== past) setSeen(way.trying);
  const gives = offers.find((o) => o === "connect" || o === "replace"), wants = state === "not_set_up" || needs(state), behind = !!past && way.trying === past, /* Somebody else tries something, and these can do nothing with it. */ apart = way.being_tried && !way.trying && !trying, begins = !trying && gives && (wants || giving), /* By the route that links a phone she had before, until any can be linked here. */ again = !trying && way.id === "whatsapp" && !gives && state !== "not_set_up";
  // What the page says mends it is what it offers: the code to scan where that is linked again from here.
  const why = state !== "waiting" && (kind === "chat" && state === "needs_you" ? letGo(way, again ? "scan" : others ? "again" : atHost(way) ? "host" : way.way) : whyOut(way));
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
      {state === "unused" && !trying && <p className="note"><span>{p("con.unused")} <Link className="cp-go" to={`/panel/behaviour/${kind === "models" ? "llm" : "search"}.provider` as never}>{p("con.choose")}<ArrowRight className="i" aria-hidden="true" /></Link></span></p>}
      {apart && <p className="note" role="status"><span>{p("con.tried", { name })}</span></p>}
      {trying && <Making key={trying} id={trying} own={own} way={way} onEnd={ended} />}
      {begins && (way.way === "paste" ? <Give way={way} onBegun={begun} onSaid={setSaid} onLeave={wants ? undefined : () => setGiving(false)} /> : <Elsewhere way={way} onBegun={begun} onSaid={setSaid} onLeave={wants ? undefined : () => setGiving(false)} />)}
      {again && <LinkAgain out={state === "needs_you"} />}
      {!begins && !trying && <Does way={way} all={all} onDo={() => { did.current = true; setSaid(null); }} onReplace={gives === "replace" ? () => { setSaid(null); setGiving(true); } : undefined} />}
      {!offers.length && !trying && !behind && !apart && (!again || others) && <p className="soft">{p(others ? "ways.others" : held && way.way !== "scan" ? "con.heldAtHost" : wants && way.way !== "host" && kind === "chat" && !way.bound && !everything ? "con.everyAction" : "con.doneAtHost")}</p>}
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

type Beginning = { way: Way; onBegun: (own: Own) => void; onSaid: (how: Connecting | null) => void; onLeave: (() => void) | undefined };
/** Asks for a connection to be made. Where no answer came, it is looked for by its id before anybody is told so: what was given is sent once. */
function useBegin({ onBegun, onSaid }: Pick<Beginning, "onBegun" | "onSaid">) {
  const { act, busy, failure } = useActHere();
  const go = async (asked: Begins, key?: CryptoKey): Promise<Connecting | null> => {
    const id = crypto.randomUUID();
    let came: Connecting | null = null;
    onSaid(null);
    await act(async (person) => {
      const done = await withProof(() => begin(person, id, asked)).catch((e) => { if (e instanceof SignedOut) throw e; return { outcome: "unavailable" as const, payload: undefined }; });
      came = done.payload ?? (done.outcome === "unavailable" ? await lookAt(id).catch(() => null) : null);
      return came ? { outcome: "complete" } : done;
    });
    const is = came as Connecting | null;
    if (is?.outcome === "rejected") onSaid(is);
    else if (is) onBegun({ id, ...(key && { key }), ...(is.url && !secure(is.url) && { unsafe: is.url }) });
    return is;
  };
  return { go, busy, failure };
}

/** Where a credential comes from, at the service's own address. */
const SOURCE: Partial<Record<string, string>> = { telegram: "https://t.me/BotFather", discord: "https://discord.com/developers/applications" };
/** What the service asks for, pasted. What is typed stands in the field and nowhere else: it is in no state, no cache and no address, and it goes with the field. */
function Give({ way, onLeave, ...on }: Beginning) {
  const { id, asks, revision, offers } = way, name = nameOfWay(way), told = asks[0] === "token" ? "token" : "key", uid = useId(), form = useRef<HTMLFormElement>(null);
  const { go, busy, failure } = useBegin(on), [fault, setFault] = useState(false), [typed, setTyped] = useState(false), [shown, setShown] = useState(false), replaces = offers.includes("replace");
  useOnlyHere(typed);
  const fields = () => [...form.current!.querySelectorAll("input")];
  useEffect(() => { if (onLeave) fields()[0]?.focus({ preventScroll: true }); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const give = async (e: FormEvent) => {
    e.preventDefault();
    const each = fields().map((f) => [f.name, f.value.trim()] as const), bad = each.findIndex(([, v]) => v.length < VALUE.least || v.length > VALUE.most || !/^[!-~]*$/.test(v));
    setFault(bad >= 0);
    if (bad >= 0) return fields()[bad]!.focus();
    const came = await go({ kind: "give_credential", subject: id, values: Object.fromEntries(each), revision });
    if (came && form.current) { for (const f of fields()) f.value = ""; setTyped(false); }
  };
  return (
    <form ref={form} className="cp-give" autoComplete="off" onSubmit={(e) => void give(e)} onKeyDown={(e) => { if (e.key === "Escape") onLeave?.(); }}>
      <h2>{p(!replaces ? "con.give" : way.kind === "chat" && needs(way.state) ? "con.again" : `con.do.replace.${told}`, { name })}</h2>
      {way.kind === "chat" || way.kind === "posts" ? <ol>{(["1", "2", "3"] as const).map((n) => <li key={n}>{p(id === "telegram" || id === "discord" ? `con.how.${id}.${n}` : `con.how.other.${n}`, { name })}{n === "1" && SOURCE[id] && <> <a href={SOURCE[id]} target="_blank" rel="noreferrer">{p(id === "telegram" ? "con.how.telegram.go" : "con.how.discord.go")}<ArrowUpRight className="i" aria-hidden="true" /></a></>}</li>)}</ol> : <p>{id === "models" ? p("con.how.anyKey") : p("con.how.key", { name })}</p>}
      {way.kind === "chat" && !way.bound && <p className="note"><span>{p("con.first")}</span></p>}
      {asks.map((ask) => (
        <div key={ask} className="cp-secret">
          <label htmlFor={`${uid}-${ask}`}>{p(ask === "token" ? "con.token" : ask === "key" ? "ways.key" : "con.secret")}</label>
          <InputGroup>
            <InputGroupInput id={`${uid}-${ask}`} name={ask} type={shown ? "text" : "password"} autoComplete="off" autoCapitalize="off" autoCorrect="off" spellCheck={false} data-1p-ignore data-lpignore="true" data-bwignore aria-invalid={fault || undefined} aria-describedby={`${uid}-note`} onInput={(e) => { setTyped(!!e.currentTarget.value); setFault(false); }} />
            <InputGroupAddon align="inline-end"><InputGroupButton size="icon-sm" aria-label={p(shown ? "con.hide" : "con.show")} aria-pressed={shown} onClick={() => setShown(!shown)}>{shown ? <EyeOff aria-hidden="true" /> : <Eye aria-hidden="true" />}</InputGroupButton></InputGroupAddon>
          </InputGroup>
          <p id={`${uid}-note`} className="small soft">{p("con.never")}</p>
        </div>
      ))}
      {fault && <p role="alert" className="small danger">{p(`con.fault.${told}`)}</p>}
      {failure}
      <div><Button type="submit" disabled={busy}>{busy && <LoaderCircle className="turning" aria-hidden="true" />}{p("con.try")}</Button>{onLeave && <Button type="button" variant="ghost" onClick={onLeave}>{p("do.leave")}</Button>}</div>
    </form>
  );
}
/** One that a phone scans or that somebody signs in to at the provider. */
function Elsewhere({ way, onLeave, onBegun, onSaid }: Beginning) {
  const name = nameOfWay(way), scan = way.way === "scan", /* One that she had is connected again, whatever it takes. */ again = way.offers.includes("replace") || needs(way.state), [away, setAway] = useState(false), { go, busy, failure } = useBegin({ onSaid, onBegun });
  const start = async () => {
    if (scan) { const { own, key } = await makeKey(); return void (await go({ kind: "link_account", subject: way.id, key, revision: way.revision }, own)); }
    const url = (await go({ kind: "sign_in_there", subject: way.id, revision: way.revision }))?.url;
    if (url && secure(url)) { setAway(true); leaving.to(url); }
  };
  return (
    <div className="cp-give">
      <h2>{p(again ? "con.again" : scan ? "con.give" : "con.sign", { name })}</h2>
      <p>{p(scan ? "con.scanNote" : "con.signNote", { name })}</p>
      {way.kind === "chat" && !way.bound && <p className="note"><span>{p("con.first")}</span></p>}
      {failure}
      <div><Button disabled={busy || away} onClick={() => void start()}>{p(scan ? "con.scanGo" : "con.signGo", { name })}</Button>{onLeave && <Button variant="ghost" onClick={onLeave}>{p("do.leave")}</Button>}</div>
    </div>
  );
}

const LOOK_MS = 2_000;
/** One that ended without anything to show for it. */
const endedBy = (way: Way, id: string, reason: Connecting["reason"]): Connecting => ({ id, subject: way.id, outcome: "rejected", state: null, reason, account: null });
/** One that is being made, by whoever asked for it. It is asked after until it has ended, and that is what keeps a code going. How one ended that somebody else began is told to them alone, so of that nothing is said here (`null`) but what came of what was pressed on this page. */
function Making({ id, own, way, onEnd }: { id: string; own: Own | null; way: Way; onEnd: (how: Connecting | null) => void }) {
  const client = useQueryClient(), name = nameOfWay(way), here = useRef<HTMLDivElement>(null), [rows, setRows] = useState<string[] | null>(null);
  const { data, error, isFetched, refetch } = useQuery({ queryKey: ["managed", "panel", "connecting", id], queryFn: async () => ({ is: await lookAt(id) }), refetchInterval: ({ state }) => (state.data?.is && state.data.is.outcome !== "pending" ? false : LOOK_MS), staleTime: 0, gcTime: 0, retry: false });
  const { ask, busy, says } = useChange(({ reason }) => (reason === "left" ? null : p(`con.why.${reason as "failed"}`, { name }))), is = data?.is ?? null, over = isFetched && !error && (is ? is.outcome !== "pending" : true), state = is?.state ?? "asked", sealed = is?.sealed;
  // A yes or a no is an operation of its own, and is followed by its own id. Whether it ended this one is seen once this one is read again.
  const [answering, setAnswering] = useState(false), [came, setCame] = useState<Connecting | null>(null);
  const say = async (what: { yes: string } | "no") => {
    setAnswering(true);
    const done = (await ask(what === "no" ? { kind: "leave_connecting", subject: way.id, trying: id } : { kind: "accept_account", subject: way.id, trying: id, account: what.yes }))?.payload as Connecting | undefined, now = done && (await refetch());
    if (now?.isSuccess && !now.data.is) setCame(what === "no" ? (done!.outcome === "complete" ? endedBy(way, id, "left") : null) : done!.outcome === "pending" ? null : { ...done!, account: done!.account ?? what.yes });
    setAnswering(false);
  };
  // The key to a code is held by this page alone, so nothing may load it anew meanwhile.
  useOnlyHere(!!own?.key);
  // What was pressed is gone, so the keyboard goes on here.
  useEffect(() => { if (own) here.current?.focus({ preventScroll: true }); }, [own]);
  useEffect(() => {
    let on = true;
    if (sealed && own?.key) void openCode(sealed, own.key, id).then((code) => { if (on) setRows(code); }, () => {});
    return () => { on = false; };
  }, [sealed, own, id]);
  const end = useRef(onEnd);
  useEffect(() => { end.current = onEnd; });
  useEffect(() => {
    if (!over || answering) return;
    void client.invalidateQueries({ queryKey: ["managed"], predicate: ({ queryKey }) => queryKey[2] !== "connecting" });
    end.current(is ?? came ?? (own ? endedBy(way, id, "no_such_attempt") : null));
  }, [over, answering]); // eslint-disable-line react-hooks/exhaustive-deps
  const answered = state === "answered" && is?.account;
  return (
    <div ref={here} className="cp-give" tabIndex={-1} aria-labelledby={`making-${id}`} role="group">
      <h2 id={`making-${id}`}>{p(answered ? "con.whose" : "con.making", { name })}</h2>
      {answered ? <p className="cp-account">{is.account}</p> : <p role="status" className="cp-noted"><LoaderCircle className="i" aria-hidden="true" /><span>{error ? p("con.at.away") : state === "showing" && !own?.key ? p("con.at.elsewhere") : p(`con.at.${state === "showing" && way.id === "whatsapp" ? "showing.whatsapp" : state === "answered" ? "trying" : state}`, { name })}</span></p>}
      {state === "showing" && rows && !error && <Code rows={rows} label={p("con.code", { name })} />}
      {answered && <p>{p("con.meant", { name })}</p>}
      {way.credential && way.state === "connected" && !answered && <p className="small soft">{p("con.meanwhile")}</p>}
      {own?.unsafe && <p className="small danger cp-raw" role="alert">{p("con.unsafe", { address: own.unsafe })}</p>}
      {says}
      <div>
        {answered && <Button disabled={busy} onClick={() => void say({ yes: is.account! })}>{p("con.yes")}</Button>}
        <Button variant={answered ? "outline" : "ghost"} disabled={busy} onClick={() => void say("no")}>{p(answered ? "con.no" : "con.stop")}</Button>
      </div>
    </div>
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
