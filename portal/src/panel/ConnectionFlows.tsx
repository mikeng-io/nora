import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowUpRight, Eye, EyeOff, LoaderCircle } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Button } from "@portal/ui/button";
import { InputGroup, InputGroupAddon, InputGroupButton, InputGroupInput } from "@portal/ui/input-group";
import { begin, lookAt, type Begins } from "../api/change";
import { SignedOut } from "../api/client";
import { VALUE, type Connecting, type Connection as Way } from "../api/panel";
import { leaving } from "../gate/Provider";
import { Code } from "../manage/LinkAgain";
import { makeKey, openCode } from "../manage/sealed";
import { useOnlyHere } from "../shell/onlyHere";
import { withProof } from "../shell/proof";
import { secure } from "../shell/secure";
import { useActHere } from "../you/keyboard";
import { useChange } from "./change";
import { nameOfWay } from "./Connections";
import { needs } from "./parts";
import { p } from "./words";

/** One that this page asked for. `key`: what opens its code, held by this page alone. */
export type Own = { id: string; key?: CryptoKey; /** Where she would have somebody sign in, which no browser should open. */ unsafe?: string };
export type Beginning = { way: Way; onBegun: (own: Own) => void; onSaid: (how: Connecting | null) => void; onLeave: (() => void) | undefined };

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
export function Give({ way, onLeave, ...on }: Beginning) {
  const { id, asks, revision, offers } = way, name = nameOfWay(way), told = asks[0] === "token" ? "token" : "key", uid = useId(), form = useRef<HTMLFormElement>(null);
  const { go, busy, failure } = useBegin(on), [fault, setFault] = useState(false), [typed, setTyped] = useState(false), [shown, setShown] = useState(false), replaces = offers.includes("replace");
  useOnlyHere(typed);
  const fields = () => [...form.current!.querySelectorAll("input")];
  useEffect(() => { if (onLeave) fields()[0]?.focus({ preventScroll: true }); }, []);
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
export function Elsewhere({ way, onLeave, onBegun, onSaid }: Beginning) {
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
export function Making({ id, own, way, onEnd }: { id: string; own: Own | null; way: Way; onEnd: (how: Connecting | null) => void }) {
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
  }, [over, answering]);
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
