import { ArrowUpRight } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Button } from "@portal/ui/button";
import { Input } from "@portal/ui/input";
import type { Awaited, Claimed } from "../api/panel";
import { Brand } from "../gate/Brand";
import { parts } from "../i18n";
import { Words } from "../manage/parts";
import { nowMs } from "../now";
import { useOnlyHere } from "../shell/onlyHere";
import { platformName } from "../shell/people";
import { hourMinute } from "../time";
import { settle } from "../you/keyboard";
import { useChange } from "./change";
import { p, type Word } from "./words";
import { en } from "./words/en";

/** Whose chat a code came from, enough to know one's own by and no more. */
const called = ({ platform, name, digits }: NonNullable<Claimed["account"]>) => parts([platformName(platform), name, digits && p("own.ends", { digits })]);

/** One's first chat account, which needs no sign-in at the platform: whoever holds the passkey says that they are about to write to her, and types what she answered in their own chat. The code stands in the field alone. */
export function OwnAccount() {
  const [waits, setWaits] = useState<Awaited | null>(null), [over, setOver] = useState(false), [code, setCode] = useState(""), [from, setFrom] = useState<NonNullable<Claimed["account"]> | null>(null), id = useId(), ends = useRef<HTMLDivElement>(null);
  const { ask, busy, says, forget } = useChange(({ reason }) => (reason === "account_unconfirmed" ? null : `own.why.${reason}` in en ? p(`own.why.${reason}` as Word) : undefined));
  useOnlyHere(!!code);
  // She answers strangers for some minutes alone.
  useEffect(() => {
    if (!waits) return;
    const ended = setTimeout(() => { setWaits(null); setFrom(null); setCode(""); setOver(true); }, Math.max(0, Date.parse(waits.until) - nowMs()));
    return () => clearTimeout(ended);
  }, [waits]);
  useEffect(() => { if (waits || from) settle(ends.current); }, [waits, from]);
  const begin = async () => {
    setOver(false);
    const came = await ask({ kind: "await_account" }), it = came?.payload as Partial<Awaited> | undefined;
    if (came?.outcome === "complete" && it?.until && it.reach) setWaits({ until: it.until, reach: it.reach });
  };
  const claim = async (confirmed: boolean) => {
    const came = await ask({ kind: "claim_account", code: code.trim(), confirmed }), { reason, account } = (came?.payload ?? {}) as Claimed;
    setFrom(reason === "account_unconfirmed" && account ? account : null);
    // The wait is over by this, so only a new one leads on.
    if (reason === "not_waiting") { setWaits(null); setCode(""); }
  };
  const bring = (e: FormEvent) => { e.preventDefault(); if (code.trim()) void claim(false); };
  if (!waits) return (
    <>
      <p>{p("own.how")}</p>
      {over && <p className="note" role="status">{p("own.over")}</p>}
      {says}
      <div><Button disabled={busy} onClick={() => void begin()}>{p("own.begin")}</Button></div>
    </>
  );
  return (
    <div ref={ends} tabIndex={-1} className="cp-own">
      <ol className="cp-how-to">
        <li>{p("own.1", { until: hourMinute(Date.parse(waits.until)) })}
          <ul className="cp-reach">{waits.reach.map(({ platform, account, url }) => <li key={platform}><Brand of={platform} /><span><b>{account}</b><span className="small soft">{parts([platformName(platform), platform === "discord" && p("own.discord")])}</span></span>{url && <a href={url} target="_blank" rel="noreferrer" className="cp-go">{p("own.open")}<ArrowUpRight className="i" aria-hidden="true" /></a>}</li>)}</ul>
        </li>
        <li>{p("own.2")}<div className="cp-say"><Words>!!!link</Words></div></li>
        <li>{p("own.3")}
          {from ? (
            <div className="cp-ask swap" role="group" aria-label={p("own.sure")}>
              <p role="status"><b>{called(from)}</b><br />{p("own.sureNote")}</p>
              <div><Button disabled={busy} onClick={() => void claim(true)}>{p("own.mine")}</Button><Button variant="ghost" disabled={busy} onClick={() => { setFrom(null); setCode(""); forget(); }}>{p("own.notMine")}</Button></div>
            </div>
          ) : (
            <form onSubmit={bring}>
              <label htmlFor={id} className="sr">{p("own.code")}</label>
              <Input id={id} autoComplete="off" autoCapitalize="characters" spellCheck={false} maxLength={32} placeholder={p("own.code")} value={code} onChange={(e) => { setCode(e.target.value); forget(); }} />
              <Button type="submit" disabled={busy || !code.trim()}>{p("own.bring")}</Button>
            </form>
          )}
        </li>
      </ol>
      {says}
    </div>
  );
}
