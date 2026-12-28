import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight, CircleCheck } from "lucide-react";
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
import { sentences } from "../status/words";
import { hourMinute } from "../time";
import { settle } from "../you/keyboard";
import { useChange, type Refused } from "./change";
import { useConnections, type Asking } from "./connected";
import { brought, endOf, keepWait, lasting, lastsOf, useWait } from "./waits";
import { p, type Word } from "./words";
import { en } from "./words/en";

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

/** One that shows no more than its end finds nobody. */
const whole = (account: string | null | undefined) => (account && !/^(…|\.{3})/.test(account) ? account : null);
/** How somebody gets to her there. Where her account isn't told that is said, for the platform alone finds nobody. */
const HINTS: Partial<Record<string, Word>> = { signal: "own.at.number", whatsapp: "own.at.number", telegram: "own.at.telegram", discord: "own.at.discord", instagram: "own.at.instagram" };
function Reach({ at, told }: { at: NonNullable<OfFirst["reach"]>; told: Asking }) {
  const { items } = useConnections(told);
  return (
    <ul className="cp-reach">{at.map(({ platform, account }) => {
      const name = whole(account) ?? whole(items.find((c) => c.id === platform)?.account), hint = HINTS[platform];
      return (
        <li key={platform}>
          <Brand of={platform} />
          <span><b>{platformName(platform)}</b><span className="small soft">{sentences([(name || platform === "discord") && p(hint ?? "own.at.other"), !name && p("own.at.unknown")])}</span></span>
          {name && <span className="cp-say"><Words>{name}</Words></span>}
        </li>
      );
    })}</ul>
  );
}

/** Whose chat a code came from, each thing by its own name: what a chat calls itself may read like a number, or like anybody. */
const From = ({ of: { platform, name, digits } }: { of: CameFrom }) => (
  <dl className="told cp-whose">
    <div><dt>{p("own.whose.where")}</dt><dd><Brand of={platform} />{platformName(platform)}</dd></div>
    <div><dt>{p("own.whose.name")}</dt><dd>{name === null ? <span className="soft">{p("own.whose.untold")}</span> : <bdi>{name}</bdi>}</dd></div>
    <div><dt>{p("own.whose.digits")}</dt><dd>{digits === null ? <span className="soft">{p("own.whose.untold")}</span> : p("own.ends", { digits })}</dd></div>
  </dl>
);

/** One's first chat account, which needs no sign-in at the platform: whoever holds the passkey says that they are about to write to her, and types what she answered in their own chat. The code stands in the field, and once it was sent beside whose it is, so that what is confirmed is what was shown.
    That they wait is hers to know, and this device's (./waits.ts). On another device the code is typed without that, for to begin anew would end the one before. */
export function OwnAccount({ told }: { told: Asking }) {
  const { person } = session.use(), client = useQueryClient(), done = brought.use() !== null, wait = useWait(person), { data: at, isFetched } = useQuery(lasting(person, wait?.id));
  const [over, setOver] = useState(false), [has, setHas] = useState(false), [code, setCode] = useState(""), [from, setFrom] = useState<{ account: CameFrom; code: string; id: string } | null>(null), [theirs, setTheirs] = useState(false), [nowhere, setNowhere] = useState(false);
  /** Whether one was confirmed of which nobody knows what became. */
  const [unsure, setUnsure] = useState(false);
  const id = useId(), box = useRef<HTMLDivElement>(null), view = from ? "whose" : wait ? "waits" : has ? "code" : "begin", seen = useRef(view);
  const { ask, busy, says, forget } = useChange(whyNot), round = useRef(0);
  useOnlyHere(!!code || !!from);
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

  const begin = async () => {
    setOver(false);
    setNowhere(false);
    const came = await ask({ kind: "await_account" }), lasts = lastsOf(came), its = came?.payload?.id;
    // Whoever left meanwhile leaves nothing on the device.
    if (!lasts || !its || !person || session.get().person !== person) return;
    if (!lasts.until) return setOver(true);
    // No code can come, so there is nothing to wait for.
    if (!lasts.reach?.length) return setNowhere(true);
    client.setQueryData(lasting(person, its).queryKey, lasts);
    keepWait({ person, id: its, until: endOf(lasts.until, came?.when) });
    setHas(false);
  };
  const where = async () => {
    const lasts = lastsOf(await ask({ kind: "await_account" }, wait!.id));
    if (lasts) client.setQueryData(lasting(person, wait!.id).queryKey, lasts);
  };
  /** Asks whose a code is, under an id of its own. With what she said of it (`sure`) that is confirmed, by the same code and id. */
  const claim = async (sure: typeof from) => {
    const sent = sure?.code ?? code.normalize("NFKC").trim(), by = sure?.id ?? crypto.randomUUID(), asked = round.current;
    const came = await ask({ kind: "claim_account", code: sent, confirmed: !!sure }, by), { reason, account } = (came?.payload ?? {}) as Partial<OfFirst>, is = came?.payload?.outcome;
    // Somebody else may be here by now.
    if (session.get().person !== person) return;
    // She has one by now, here or from elsewhere.
    if (came?.outcome === "complete" || reason === "account_held") void client.invalidateQueries({ queryKey: q.accounts.queryKey });
    if (came?.outcome === "complete") {
      if (sure) brought.set(account ?? sure.account);
      return end({ over: false });
    }
    if (sure && came?.outcome === "unavailable") {
      if (is !== "unavailable") setUnsure(true);
      // By this id she would say the same for ever. One of which nothing is known goes on by it, for it may have come.
      if (is) setFrom((now) => now && { ...now, id: crypto.randomUUID() });
      return;
    }
    // She tells one code from another only for whoever still waits, so none was taken.
    if (reason && WAITING.includes(reason)) setUnsure(false);
    // It ended before she answered, so nothing is asked about what was typed for it.
    if (!sure && asked !== round.current) return forget();
    if (reason === "account_unconfirmed" && account) { setFrom({ account, code: sent, id: by }); setCode(""); }
    // Only a new one leads on from there, or none is wanted.
    else if (reason === "not_waiting" || reason === "account_held") end({ over: false });
    else if (reason) { setFrom(null); if (SPENT.includes(reason)) setCode(""); }
  };
  const bring = (e: FormEvent) => { e.preventDefault(); setTheirs(false); if (code.trim()) void claim(null); };
  const doubt = unsure && <div className="note" role="status"><p>{p("own.unsure")}</p><div className="cp-say"><Words>!!!unlink</Words></div></div>;
  const only = <b id={`${id}-only`}>{p("own.3.only")}</b>, type = (
    <>
      {doubt || (theirs && <p className="note" role="status">{p("own.left")}</p>)}
      <form onSubmit={bring}>
        <label htmlFor={id} className="sr">{p("own.code")}</label>
        <Input id={id} aria-describedby={`${id}-only`} autoComplete="off" autoCapitalize="characters" autoCorrect="off" spellCheck={false} maxLength={64} readOnly={busy} placeholder={p("own.code")} value={code} onChange={(e) => { setCode(e.target.value); forget(); }} />
        <Button type="submit" disabled={busy || !code.trim()}>{p("own.bring")}</Button>
      </form>
      {says}
    </>
  );
  // It is done, and the page has only yet to read so.
  if (done) return null;
  return (
    <div ref={box} tabIndex={-1} className="cp-own" {...(from && { role: "group", "aria-labelledby": `${id}-whose` })}>
      {from ? (
        <div className="cp-ask swap">
          <h3 id={`${id}-whose`}>{p("own.sure")}</h3>
          <From of={from.account} />
          <p>{p(from.account.digits === null ? "own.nameAlone" : "own.anyName")}</p>
          <p><b>{p("own.sureNote")}</b></p>
          {says}
          <div><Button disabled={busy} onClick={() => void claim(from)}>{p("own.mine")}</Button><Button variant="ghost" disabled={busy} onClick={() => { setFrom(null); setTheirs(true); forget(); }}>{p("own.notMine")}</Button></div>
        </div>
      ) : wait ? (
        <ol className="cp-how-to">
          <li>{p("own.1", { until: hourMinute(wait.until) })}
            {at?.reach ? <Reach at={at.reach} told={told} /> : isFetched && <div className="cp-where"><Button variant="outline" size="sm" disabled={busy} onClick={() => void where()}>{p("own.where")}</Button></div>}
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
          {nowhere && <p className="note" role="status"><span>{p("own.nowhere")}{told.keys && <> <Link to={"/panel/connections" as never} className="cp-go">{p("page.connections")}<ArrowRight className="i" aria-hidden="true" /></Link></>}</span></p>}
          {says}
          <div className="cp-begins"><Button disabled={busy} onClick={() => void begin()}>{p("own.begin")}</Button><Button variant="ghost" disabled={busy} onClick={() => { setOver(false); setNowhere(false); setHas(true); forget(); }}>{p("own.have")}</Button></div>
        </>
      )}
    </div>
  );
}

/** That it is done, and how it is undone from there, for as long as the page is open on which it was. `keys`: whether nothing else there has the keyboard next. */
export function Brought({ keys }: { keys: boolean }) {
  const done = brought.use(), note = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => brought.set(null), []);
  useEffect(() => { if (done && keys) settle(note.current); }, [done, keys]);
  return (
    <div role="status" ref={note} tabIndex={-1} className="cp-brought">
      {done && <div><p><CircleCheck className="i" aria-hidden="true" /><b>{p("own.done", { platform: platformName(done.platform) })}</b></p><p>{p("own.undo")}</p><div className="cp-say"><Words>!!!unlink</Words></div></div>}
    </div>
  );
}
