import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowLeft, ArrowRight, ArrowUpRight, Check, Eye, EyeOff, LoaderCircle, TriangleAlert } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle, AlertDialogTrigger } from "@portal/ui/alert-dialog";
import { Button } from "@portal/ui/button";
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupInput } from "@portal/ui/input-group";
import { begin, lookAt, type Begins } from "../api/change";
import { SignedOut } from "../api/client";
import type { Connecting, Connection as Way, Lack } from "../api/panel";
import { parts } from "../i18n";
import { Code, LinkAgain } from "../manage/LinkAgain";
import { makeKey, openCode } from "../manage/sealed";
import { useOnlyHere } from "../shell/onlyHere";
import { withProof } from "../shell/proof";
import { sentences } from "../status/words";
import { Held } from "../threads/ReadNotice";
import { age, clock } from "../time";
import { settle, useActHere } from "../you/keyboard";
import { useChange } from "./change";
import { useConnections } from "./connected";
import { givenAs, MarkOf, nameOfWay, purposeOf, whyOut } from "./Connections";
import { answers } from "./how";
import { Facts, Head, needs, Stands } from "./parts";
import { p } from "./words";

/** One connection at its own address: how it stands, and whatever can be done with it. */
export function Connection({ told, id }: { told: Parameters<typeof useConnections>[0]; id: string }) {
  const read = useConnections(told), way = read.items.find((c) => c.id === id);
  if (way) return <One key={id} way={way} all={read.items} />;
  return <><Back /><Head title={p("page.connections")} /><Held read={read} what={p("read.connections")} many={3}>{() => <p className="soft">{p("con.unknown")}</p>}</Held></>;
}
const Back = () => <Link to={"/panel/connections" as never} className="cp-back-to"><ArrowLeft className="i" aria-hidden="true" />{p("page.connections")}</Link>;

/** One that this page asked for. `key`: what opens its code, held by this page alone. */
type Own = { id: string; key?: CryptoKey };
function One({ way, all }: { way: Way; all: Way[] }) {
  const { offers, state, at_host: atHost, kind, account, since, last_written_at: last, lacks = [] } = way, name = nameOfWay(way);
  const [own, setOwn] = useState<Own | null>(null), [giving, setGiving] = useState(false), [said, setSaid] = useState<Connecting | null>(null), [seen, setSeen] = useState<string | null>(null), trying = own?.id ?? seen;
  // One that somebody else began is followed to its end as well, though it is gone from the list by then.
  if (!own && way.trying && way.trying !== seen && way.trying !== said?.id) setSeen(way.trying);
  const gives = offers.find((o) => o === "connect" || o === "replace"), wants = state === "not_set_up" || needs(state), begins = !trying && gives && (wants || giving);
  const ended = (how: Connecting) => { setSaid(how); setOwn(null); setSeen(null); setGiving(how.outcome !== "complete"); };
  const begun = (one: Own) => { did.current = true; setSaid(null); setOwn(one); };
  const facts: [string, ReactNode][] = [
    [p("ways.since"), since && clock(since)], [p("ways.account"), account ?? (way.bound ? p("con.bound") : null)], [p(way.asks[0] === "token" ? "con.token" : "ways.key"), givenAs(way)], [p("ways.wrote"), kind === "chat" && last && age(last)],
  ];
  // What was pressed may be gone once it is done. The keyboard then goes on where that stood.
  const main = useRef<HTMLDivElement>(null), did = useRef(false);
  useEffect(() => { if (did.current && !own) settle(main.current); }, [state, said, own]);
  return (
    <>
      <Back />
      <div className="cp-top"><span className="tile"><MarkOf {...way} /></span><div><h1>{name}</h1><p className="soft">{purposeOf(way)}</p></div><Stands state={state} /></div>
      <div className="cp-one-way">
        <div ref={main} tabIndex={-1}>
          {said && <Ended how={said} way={way} />}
          {needs(state) && state !== "waiting" && !trying && !said && <p className="note bad"><span>{whyOut(way)}</span></p>}
          {state === "unused" && !trying && <p className="note"><span>{p("con.unused")} <Link className="cp-go" to={`/panel/behaviour/${kind === "models" ? "llm" : "search"}.provider` as never}>{p("con.choose")}<ArrowRight className="i" aria-hidden="true" /></Link></span></p>}
          {trying && <Making key={trying} id={trying} own={own} way={way} onEnd={ended} />}
          {begins && (way.way === "paste" ? <Give way={way} onBegun={begun} onSaid={setSaid} onLeave={wants ? undefined : () => setGiving(false)} /> : <Elsewhere way={way} onBegun={begun} onSaid={setSaid} onLeave={wants ? undefined : () => setGiving(false)} />)}
          {!trying && way.id === "whatsapp" && !gives && <LinkAgain out={state === "needs_you"} />}
          {!begins && !trying && <Does way={way} all={all} onDo={() => { did.current = true; setSaid(null); }} onReplace={gives === "replace" ? () => { setSaid(null); setGiving(true); } : undefined} />}
          {!offers.length && !trying && <p className="soft">{p(atHost ? "con.heldAtHost" : wants && gives === undefined && way.way !== "host" && kind === "chat" && !way.bound ? "con.everyAction" : "con.doneAtHost")}</p>}
          {lacks.length > 0 && state === "connected" && <Lacking lacks={lacks} name={name} />}
        </div>
        {(facts.some(([, is]) => is) || kind === "chat") && <aside><h2>{p("con.now")}</h2><Facts all={facts} />{kind === "chat" && <p className="small soft">{p("ways.private")}</p>}</aside>}
      </div>
    </>
  );
}

const stops = (way: Way, all: Way[]) => (answers(way, all) ? p("con.stops.talking") : p(`con.stops.${way.kind}`, { name: nameOfWay(way) }));

/** What can be done with one that is there. What ends something is asked once more, with what stops, what stays and what it takes to come back. */
function Does({ way, all, onDo, onReplace }: { way: Way; all: Way[]; onDo: () => void; onReplace: (() => void) | undefined }) {
  const { offers, revision, id } = way, name = nameOfWay(way), told = way.asks[0] === "token" ? "token" : "key", last = way.kind === "chat" && !all.some((c) => c.kind === "chat" && c.id !== id && c.state === "connected");
  const { ask, busy, says } = useChange(({ reason }) => p(`con.why.${reason as "failed"}`, { name }));
  const to = (kind: "pause_connection" | "resume_connection" | "disconnect") => { onDo(); return ask({ kind, subject: id, revision }); };
  const back = p(way.way === "scan" ? "con.back.scan" : way.way === "sign_in" ? "con.back.sign_in" : `con.back.${told}`, { name });
  return (
    <>
      <ul className="cp-acts">
        {offers.includes("resume") && <Act name={p("con.do.resume")} note={p("con.do.resumeNote")}><Button disabled={busy} onClick={() => void to("resume_connection")}>{p("con.do.resumeGo")}</Button></Act>}
        {onReplace && <Act name={p(way.way === "scan" ? "con.do.relink" : way.way === "sign_in" ? "con.do.sign" : `con.do.replace.${told}`)} note={p("con.do.replaceNote")}><Button variant="outline" disabled={busy} onClick={onReplace}>{p(way.way === "scan" ? "con.do.relinkGo" : way.way === "sign_in" ? "con.do.signGo" : "con.do.replaceGo")}</Button></Act>}
        {offers.includes("pause") && <Act name={p("con.do.pause")} note={p("con.do.pauseNote")}><Sure name={p("con.do.pauseGo")} busy={busy} title={p("con.sure.pause", { name })} go={p("con.do.pauseGo")} onSure={() => void to("pause_connection")} all={[[p("con.sure.stops"), sentences([stops(way, all), last && p("con.sure.last")])], [p("con.sure.stays"), p("con.sure.paused")]]} /></Act>}
        {offers.includes("disconnect") && <Act name={p("con.do.end")} note={p("con.do.endNote")}><Sure bad name={p("con.do.endGo")} busy={busy} title={p("con.sure.end", { name })} go={p("con.do.endGo")} onSure={() => void to("disconnect")} all={[[p("con.sure.stops"), sentences([stops(way, all), last && p("con.sure.last")])], [p("con.sure.stays"), p(way.kind === "chat" ? "con.sure.keptChat" : "con.sure.kept")], [p("con.sure.back"), back]]} /></Act>}
      </ul>
      {says}
    </>
  );
}
const Act = ({ name, note, children }: { name: string; note: string; children: ReactNode }) => <li><div><b>{name}</b><span className="small soft">{note}</span></div>{children}</li>;

/** Asks once more, with everything that follows from it. */
function Sure({ name, busy, title, go, all, onSure, bad = false }: { name: string; busy: boolean; title: string; go: string; all: [string, ReactNode][]; onSure: () => void; bad?: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <AlertDialog open={open} onOpenChange={setOpen}>
      <AlertDialogTrigger render={<Button variant="outline" disabled={busy} />}>{name}</AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogHeader><AlertDialogTitle>{title}</AlertDialogTitle><AlertDialogDescription render={<div />}><Facts all={all} /></AlertDialogDescription></AlertDialogHeader>
        <AlertDialogFooter><AlertDialogCancel>{p("do.leave")}</AlertDialogCancel><AlertDialogAction variant={bad ? "destructive" : "default"} onClick={() => { setOpen(false); onSure(); }}>{go}</AlertDialogAction></AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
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
    else if (is) onBegun({ id, ...(key && { key }) });
    return is;
  };
  return { go, busy, failure };
}

/** Where a credential comes from, at the service's own address. */
const SOURCE: Partial<Record<string, string>> = { telegram: "https://t.me/BotFather", discord: "https://discord.com/developers/applications" };
/** What the service asks for, pasted. What is typed stands in the field and nowhere else: it is in no state, no cache and no address, and it goes with the field. */
function Give({ way, onLeave, ...on }: Beginning) {
  const { id, asks, revision, credential, offers } = way, name = nameOfWay(way), told = asks[0] === "token" ? "token" : "key", uid = useId(), form = useRef<HTMLFormElement>(null);
  const { go, busy, failure } = useBegin(on), [fault, setFault] = useState(false), [typed, setTyped] = useState(false), [shown, setShown] = useState(false), replaces = offers.includes("replace");
  useOnlyHere(typed);
  const fields = () => [...form.current!.querySelectorAll("input")];
  useEffect(() => { if (onLeave) fields()[0]?.focus({ preventScroll: true }); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const give = async (e: FormEvent) => {
    e.preventDefault();
    const each = fields().map((f) => [f.name, f.value.trim()] as const), bad = each.findIndex(([, v]) => !/^[!-~]{1,3000}$/.test(v));
    setFault(bad >= 0);
    if (bad >= 0) return fields()[bad]!.focus();
    const came = await go({ kind: "give_credential", subject: id, values: Object.fromEntries(each), revision });
    if (came && form.current) { for (const f of fields()) f.value = ""; setTyped(false); }
  };
  return (
    <form ref={form} className="cp-give" autoComplete="off" onSubmit={(e) => void give(e)} onKeyDown={(e) => { if (e.key === "Escape") onLeave?.(); }}>
      <h2>{p(replaces ? `con.do.replace.${told}` : "con.give", { name })}</h2>
      {way.kind === "chat" || way.kind === "posts" ? <ol>{(["1", "2", "3"] as const).map((n) => <li key={n}>{p(id === "telegram" || id === "discord" ? `con.how.${id}.${n}` : `con.how.other.${n}`, { name })}{n === "1" && SOURCE[id] && <> <a href={SOURCE[id]} target="_blank" rel="noreferrer">{p(id === "telegram" ? "con.how.telegram.go" : "con.how.discord.go")}<ArrowUpRight className="i" aria-hidden="true" /></a></>}</li>)}</ol> : <p>{p("con.how.key", { name })}</p>}
      {way.kind === "chat" && !way.bound && <p className="note"><span>{p("con.first")}</span></p>}
      {asks.map((ask) => (
        <div key={ask} className="cp-secret">
          <label htmlFor={`${uid}-${ask}`}>{p(ask === "token" ? "con.token" : ask === "key" ? "ways.key" : "con.secret")}</label>
          <InputGroup>
            <InputGroupInput id={`${uid}-${ask}`} name={ask} type={shown ? "text" : "password"} autoComplete="off" autoCapitalize="off" autoCorrect="off" spellCheck={false} data-1p-ignore data-lpignore="true" data-bwignore aria-invalid={fault || undefined} aria-describedby={`${uid}-note`} onInput={(e) => { setTyped(!!e.currentTarget.value); setFault(false); }} />
            <InputGroupAddon align="inline-end"><InputGroupButton size="icon-sm" aria-label={p(shown ? "con.hide" : "con.show")} aria-pressed={shown} onClick={() => setShown(!shown)}>{shown ? <EyeOff aria-hidden="true" /> : <Eye aria-hidden="true" />}</InputGroupButton></InputGroupAddon>
          </InputGroup>
          <p id={`${uid}-note`} className="small soft">{parts([credential && givenAs(way), p("con.never")])}</p>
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
  const name = nameOfWay(way), scan = way.way === "scan", [away, setAway] = useState(false), { go, busy, failure } = useBegin({ onSaid, onBegun });
  const start = async () => {
    if (scan) { const { own, key } = await makeKey(); return void (await go({ kind: "link_account", subject: way.id, key, revision: way.revision }, own)); }
    const url = (await go({ kind: "sign_in_there", subject: way.id, revision: way.revision }))?.url;
    if (url && /^https?:/.test(url)) { setAway(true); location.assign(url); }
  };
  return (
    <div className="cp-give">
      <h2>{p(scan ? "con.scan" : "con.sign", { name })}</h2>
      <p>{p(scan ? "con.scanNote" : "con.signNote", { name })}</p>
      {way.kind === "chat" && !way.bound && <p className="note"><span>{p("con.first")}</span></p>}
      {failure}
      <div><Button disabled={busy || away} onClick={() => void start()}>{p(scan ? "con.scanGo" : "con.signGo", { name })}</Button>{onLeave && <Button variant="ghost" onClick={onLeave}>{p("do.leave")}</Button>}</div>
    </div>
  );
}

const LOOK_MS = 2_000;
/** One that is being made, by whoever asked for it. It is asked after until it has ended, and that is what keeps a code going. */
function Making({ id, own, way, onEnd }: { id: string; own: Own | null; way: Way; onEnd: (how: Connecting) => void }) {
  const client = useQueryClient(), name = nameOfWay(way), here = useRef<HTMLDivElement>(null), [rows, setRows] = useState<string[] | null>(null);
  const { data, error, isFetched } = useQuery({ queryKey: ["managed", "panel", "connecting", id], queryFn: async () => ({ is: await lookAt(id) }), refetchInterval: ({ state }) => (state.data?.is && state.data.is.outcome !== "pending" ? false : LOOK_MS), staleTime: 0, gcTime: 0, retry: false });
  const { ask, busy, says } = useChange(({ reason }) => (reason === "left" ? null : p(`con.why.${reason as "failed"}`, { name }))), is = data?.is ?? null, over = isFetched && !error && (is ? is.outcome !== "pending" : true), state = is?.state ?? "asked", sealed = is?.sealed;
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
    if (!over) return;
    void client.invalidateQueries({ queryKey: ["managed"], predicate: ({ queryKey }) => queryKey[2] !== "connecting" });
    end.current(is ?? { id, subject: way.id, outcome: "rejected", state: null, reason: "no_such_attempt", account: null });
  }, [over]); // eslint-disable-line react-hooks/exhaustive-deps
  const answered = state === "answered" && is?.account;
  return (
    <div ref={here} className="cp-give" tabIndex={-1} aria-labelledby={`making-${id}`} role="group">
      <h2 id={`making-${id}`}>{p(answered ? "con.whose" : "con.making", { name })}</h2>
      {answered ? <p className="cp-account">{is.account}</p> : <p role="status" className="cp-noted"><LoaderCircle className="i" aria-hidden="true" /><span>{error ? p("con.at.away") : state === "showing" && !own?.key ? p("con.at.elsewhere") : p(`con.at.${state === "showing" && way.id === "whatsapp" ? "showing.whatsapp" : state === "answered" ? "trying" : state}`, { name })}</span></p>}
      {state === "showing" && rows && !error && <Code rows={rows} label={p("con.code", { name })} />}
      {answered && <p>{p("con.meant", { name })}</p>}
      {way.credential && way.state === "connected" && !answered && <p className="small soft">{p("con.meanwhile")}</p>}
      {says}
      <div>
        {answered && <Button disabled={busy} onClick={() => void ask({ kind: "accept_account", subject: way.id, trying: id, account: is.account! })}>{p("con.yes")}</Button>}
        <Button variant={answered ? "outline" : "ghost"} disabled={busy} onClick={() => void ask({ kind: "leave_connecting", subject: way.id, trying: id })}>{p(answered ? "con.no" : "con.stop")}</Button>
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
    <ul className="cp-acts">{lacks.map(({ what, url }) => <Act key={what} name={p(`con.lacks.${what}`)} note={p(`con.lacks.${what}Note`, { name })}>{url && <a className="cp-go" href={url} target="_blank" rel="noreferrer">{p(what === "invite" ? "con.lacks.inviteGo" : "con.lacks.go", { name })}<ArrowUpRight className="i" aria-hidden="true" /></a>}</Act>)}</ul>
  </section>
);
