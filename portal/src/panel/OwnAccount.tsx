import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight, CircleCheck, LoaderCircle } from "lucide-react";
import { useEffect, useId, useLayoutEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Button } from "@portal/ui/button";
import { Input } from "@portal/ui/input";
import type { CameFrom, OfFirst } from "../api/panel";
import { q } from "../api/queries";
import { Brand } from "../gate/Brand";
import { t } from "../i18n";
import { Words } from "../manage/parts";
import { nowMs, pace } from "../now";
import { useOnlyHere } from "../shell/onlyHere";
import { platformName } from "../shell/people";
import { session } from "../shell/session";
import { hourMinute } from "../time";
import { settle } from "../you/keyboard";
import { useChange, type Refused } from "./change";
import { PanelLink, panelLink } from "./link";
import { asks, brought, endOf, keepWait, lasting, lastsOf, useWait, type Lasts } from "./waits";
import { en, p, type Word } from "./words";

/** Where a chat shows her the number too, once its owner lets it. */
const NUMBERED = ["signal", "whatsapp"];
/** What leads on from a code that was right and still can't be taken is another account, so that code is no use any more. */
const SPENT: OfFirst["reason"][] = ["account_taken", "account_restricted", "account_unproven"];
/** What she says of a code while they still wait. */
const WAITING: OfFirst["reason"][] = [...SPENT, "no_such_code", "account_unconfirmed"];
/** Why she did not do it, with what leads on. */
function whyNot({ reason, account }: Refused): ReactNode | undefined {
  if (reason === "account_unconfirmed") return null;
  const of = (account as CameFrom | null | undefined)?.platform, key = `own.why.${reason}${reason === "account_unproven" && of && !NUMBERED.includes(of) ? ".never" : ""}`;
  if (!(key in en)) return undefined;
  const said = p(key as Word, { platform: platformName(of ?? "") });
  return reason === "account_held" ? <>{said} <Link to="/you" search={{ view: "control" }} className="cp-go">{p("own.toYou")}<ArrowRight className="i" aria-hidden="true" /></Link></> : said;
}

/** How somebody gets to her there. */
const HINTS: Partial<Record<string, Word>> = { signal: "own.at.number", whatsapp: "own.at.number", telegram: "own.at.telegram", discord: "own.at.discord", instagram: "own.at.instagram" };
/** Her number or name on each, as she says it herself and never from elsewhere. Where she can't, that is said, for the platform alone finds nobody. */
const Reach = ({ at }: { at: NonNullable<OfFirst["reach"]> }) => (
  <ul className="cp-reach">{at.map(({ platform, account }) => (
    <li key={platform}>
      <Brand of={platform} />
      <span><b>{platformName(platform)}</b><span className="small soft">{p(account ? (HINTS[platform] ?? "own.at.other") : "own.at.unknown")}</span></span>
      {account && <span className="cp-say"><Words>{account}</Words></span>}
    </li>
  ))}</ul>
);

/** Whether there is a platform of which she could not say how she is found there. */
const lacks = (it: Lasts | null | undefined) => !!it?.reach?.some(({ account }) => !account);

/** Whose chat a code came from, each thing by its own name: what a chat calls itself may read like a number, or like anybody. */
const From = ({ of: { platform, name, digits } }: { of: CameFrom }) => (
  <dl className="told cp-whose">
    <div><dt>{p("own.whose.where")}</dt><dd><Brand of={platform} />{platformName(platform)}</dd></div>
    <div><dt>{p("own.whose.name")}</dt><dd>{name === null ? <span className="soft">{p("own.whose.untold")}</span> : <bdi>{name}</bdi>}</dd></div>
    <div><dt>{p("own.whose.digits")}</dt><dd>{digits === null ? <span className="soft">{p("own.whose.untold")}</span> : p("own.ends", { digits })}</dd></div>
  </dl>
);

/** That nobody knows whether one that was confirmed counts, and how it is undone if it does. */
const Doubt = () => <><p>{p("own.unsure")}</p><div className="cp-say"><Words>!!!unlink</Words></div></>;

/** One's first chat account, which needs no sign-in at the platform: whoever holds the passkey says that they are about to write to her, and types what she answered in their own chat. The code stands in the field, and once it was sent beside whose it is, so that what is confirmed is what was shown.
    That they wait is hers to know, and this device's (./waits.ts). On another device the code is typed without that, for to begin anew would end the one before. `may`: whether her connections are theirs to see. */
export function OwnAccount({ may }: { may: boolean }) {
  const { person } = session.use(), client = useQueryClient(), is = brought.use(), unsure = is === "unknown", wait = useWait(person), { data: at, isFetched } = useQuery(lasting(person, wait?.id));
  const [over, setOver] = useState(false), [has, setHas] = useState(false), [code, setCode] = useState(""), [from, setFrom] = useState<{ account: CameFrom; code: string; id: string } | null>(null), [theirs, setTheirs] = useState(false), [nowhere, setNowhere] = useState(false);
  /** Whether it is where to write to her that is asked for, and not a code: what is said of it stands there. And whether she still couldn't say it when asked again. */
  const [seeks, setSeeks] = useState(false), [still, setStill] = useState(false);
  const id = useId(), box = useRef<HTMLDivElement>(null), view = from ? "whose" : wait ? "waits" : has ? "code" : "begin", seen = useRef(view);
  // What she wrote down of one doesn't tell whose it was, so that comes from what was shown.
  const { ask, busy, says, forget } = useChange((r) => whyNot({ ...r, account: r.account ?? from?.account })), round = useRef(0);
  useOnlyHere(!!code || !!from);
  useLayoutEffect(() => { asks.set(true); return () => asks.set(false); }, []);
  const end = (how: { over: boolean }) => { round.current++; keepWait(null); setFrom(null); setHas(false); setOver(how.over); };
  // She answers strangers for some minutes alone, and it may have ended before that: by wrong codes, or by another one begun elsewhere.
  const ended = at?.until === null;
  useEffect(() => {
    if (!wait) return;
    const timer = setTimeout(() => end({ over: true }), ended ? 0 : Math.max(0, wait.until - nowMs()) / pace());
    return () => clearTimeout(timer);
  }, [wait, ended]);
  // What was pressed is gone with what stood there, so the keyboard goes on in what came. And with the field goes what was typed.
  useEffect(() => { if (seen.current !== view) { seen.current = view; if (view === "begin") setCode(""); settle(box.current); } }, [view]);

  /** Reads their accounts anew: she has one by now, here or from elsewhere. */
  const holds = () => void client.invalidateQueries({ queryKey: q.accounts.queryKey });
  const begin = async () => {
    setOver(false);
    setNowhere(false);
    setSeeks(true);
    setStill(false);
    const came = await ask({ kind: "await_account" }), lasts = lastsOf(came), its = came?.payload?.id;
    // Whoever left meanwhile leaves nothing on the device.
    if (!person || session.get().person !== person) return null;
    if (came?.payload?.reason === "account_held") { holds(); end({ over: false }); }
    if (!lasts || !its) return null;
    // One that is over, or by which no code can come, is nothing to wait for.
    if (!lasts.until || !lasts.reach?.length) { end({ over: !lasts.until }); setNowhere(!!lasts.until); return null; }
    client.setQueryData(lasting(person, its).queryKey, lasts);
    keepWait({ person, id: its, until: endOf(lasts.until, came?.when) });
    setHas(false);
    // What she gave for one before it counts no more.
    setCode("");
    setTheirs(false);
    return lasts;
  };
  const where = async () => {
    setSeeks(true);
    setStill(false);
    const lasts = lastsOf(await ask({ kind: "await_account" }, wait!.id));
    if (lasts) client.setQueryData(lasting(person, wait!.id).queryKey, lasts);
    return lasts;
  };
  // She says it once for each wait. So one to which she has said nothing yet is asked by its own id, and any other has to begin anew.
  const anew = !!at?.makes_codes, shown = !!at?.reach;
  const seek = async () => {
    const lasts = await (anew ? begin() : where());
    setStill(shown && lacks(lasts));
    // What was pressed may be gone with what it asked for.
    setTimeout(() => settle(box.current));
  };
  /** Asks whose a code is, under an id of its own. With what she said of it (`sure`) that is confirmed, by the same code and id. */
  const claim = async (sure: typeof from) => {
    setSeeks(false);
    const sent = sure?.code ?? code.normalize("NFKC").trim(), by = sure?.id ?? crypto.randomUUID(), asked = round.current;
    const came = await ask({ kind: "claim_account", code: sent, confirmed: !!sure }, by), { reason, account } = (came?.payload ?? {}) as Partial<OfFirst>, wrote = came?.payload?.outcome;
    // Somebody else may be here by now.
    if (session.get().person !== person) return;
    if (came?.outcome === "complete" || reason === "account_held") holds();
    if (came?.outcome === "complete") {
      if (sure) brought.set(account ?? sure.account);
      return end({ over: false });
    }
    if (sure && came?.outcome === "unavailable") {
      if (wrote !== "unavailable") brought.set("unknown");
      // By this id she would say the same for ever. One of which nothing is known goes on by it, for it may have come.
      if (wrote) setFrom((now) => now && { ...now, id: crypto.randomUUID() });
      return;
    }
    // She tells one code from another only for whoever still waits, so none was taken.
    if (reason && WAITING.includes(reason)) brought.set(null);
    // It ended before she answered, so nothing is asked about what was typed for it.
    if (!sure && asked !== round.current) return forget();
    if (reason === "account_unconfirmed" && account) { setFrom({ account, code: sent, id: by }); setCode(""); }
    // Only a new one leads on from there, or none is wanted.
    else if (reason === "not_waiting" || reason === "account_held") end({ over: false });
    else if (reason) { setFrom(null); if (SPENT.includes(reason)) setCode(""); }
  };
  const bring = (e: FormEvent) => { e.preventDefault(); setTheirs(false); if (code.trim()) void claim(null); };
  const doubt = unsure && <div className="note" role="status"><Doubt /></div>;
  const turning = <LoaderCircle className="turning" aria-hidden="true" />, reads = busy && !seeks;
  const only = <b id={`${id}-only`}>{p("own.3.only")}</b>, type = (
    <>
      {doubt || (theirs && <p className="note" role="status">{p("own.left")}</p>)}
      <form onSubmit={bring}>
        <label htmlFor={id} className="sr">{p("own.code")}</label>
        <Input id={id} aria-describedby={`${id}-only`} autoComplete="off" autoCapitalize="characters" autoCorrect="off" spellCheck={false} maxLength={64} readOnly={busy} placeholder={p("own.code")} value={code} onChange={(e) => { setCode(e.target.value); forget(); }} />
        <Button type="submit" disabled={busy || !code.trim()}>{reads && turning}{p("own.bring")}</Button>
      </form>
      <span className="sr" role="status">{reads && p("own.reading")}</span>
      {!seeks && says}
    </>
  );
  const turns = busy && seeks && turning, asking = <span className="sr" role="status">{busy && seeks && p("own.asking")}</span>;
  // It is done, and the page has only yet to read so.
  if (is && !unsure) return null;
  return (
    <div ref={box} tabIndex={-1} className="cp-own" {...(from && { role: "group", "aria-labelledby": `${id}-whose` })}>
      {from ? (
        <div className="cp-ask swap">
          <h3 id={`${id}-whose`}>{p("own.sure")}</h3>
          <From of={from.account} />
          <p>{p(from.account.digits === null ? "own.nameAlone" : "own.anyName")}</p>
          <p><b>{p("own.sureNote")}</b></p>
          {says}
          <span className="sr" role="status">{busy && p("own.taking")}</span>
          <div><Button disabled={busy} onClick={() => void claim(from)}>{busy && turning}{p("own.mine")}</Button><Button variant="ghost" disabled={busy} onClick={() => { setFrom(null); setTheirs(true); forget(); }}>{p("own.notMine")}</Button></div>
        </div>
      ) : wait ? (
        <ol className="cp-how-to">
          <li>{p("own.1", { until: hourMinute(wait.until) })}
            {at?.reach && <Reach at={at.reach} />}
            {(shown ? lacks(at) : isFetched) && (
              <div className="cp-where">
                <Button variant="outline" size="sm" disabled={busy} onClick={() => void seek()}>{turns}{p(shown ? "begin.again" : "own.where")}</Button>
                {asking}
                {shown && <span className="small soft"><span role="status">{still && p("own.again.still")}</span>{still && t("join.sentences")}{p(anew ? "own.again.anew" : "own.again.silent")}</span>}
              </div>
            )}
            {seeks && says}
          </li>
          <li>{p("own.2")}<div className="cp-say"><Words>!!!link</Words></div><p className="small soft">{p("own.2.note")}</p></li>
          <li>{p("own.3")}{t("join.sentences")}{only}{type}</li>
        </ol>
      ) : has ? (
        <div className="cp-typed"><p>{p("own.has")}</p><p>{p("own.3")}{t("join.sentences")}{only}</p>{type}<div><Button variant="ghost" size="sm" disabled={busy} onClick={() => { setHas(false); setTheirs(false); forget(); }}>{p("own.hasNot")}</Button></div></div>
      ) : (
        <>
          <p>{p("own.how")}</p>
          {doubt}
          {over && <p className="note" role="status">{p("own.over")}</p>}
          {nowhere && <p className="note" role="status"><span>{p("own.nowhere")}{may && <> <PanelLink to={panelLink("connections")} className="cp-go">{p("page.connections")}<ArrowRight className="i" aria-hidden="true" /></PanelLink></>}</span></p>}
          {says}
          {asking}
          <div className="cp-begins"><Button disabled={busy} onClick={() => void begin()}>{turns}{p("own.begin")}</Button><Button variant="ghost" disabled={busy} onClick={() => { setOver(false); setNowhere(false); setHas(true); forget(); }}>{p("own.have")}</Button></div>
        </>
      )}
    </div>
  );
}

/** That it is done, or that this isn't known, and how it is undone from there, for as long as the page is open on which it was. `keys`: whether nothing else there has the keyboard next. */
export function Brought({ keys }: { keys: boolean }) {
  const is = brought.use(), asked = asks.use(), unsure = is === "unknown" && !asked, done = is === "unknown" ? null : is, says = unsure || !!done, note = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => brought.set(null), []);
  useEffect(() => { if (says && keys) settle(note.current); }, [says, keys]);
  return (
    <div role="status" ref={note} tabIndex={-1} className="cp-brought">
      {unsure && <div><Doubt /></div>}
      {done && <div><p><CircleCheck className="i" aria-hidden="true" /><b>{p("own.done", { platform: platformName(done.platform) })}</b></p><p>{p("own.undo")}</p><div className="cp-say"><Words>!!!unlink</Words></div></div>}
    </div>
  );
}
