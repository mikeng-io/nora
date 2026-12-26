import { useEffect, useRef, useState, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { discard, unsent } from "../conversation/unsent";
import { t, tn } from "../i18n";
import { signedOut } from "../shell/session";
import { settle, useActHere } from "./keyboard";
import { Button } from "@portal/ui/button";

/** Nora ended the session of this page, because they asked for it: nothing of theirs stays on the device. */
export function leave() {
  const { who } = unsent.get();
  if (who !== null) discard(who);
  signedOut();
}

/** One kind of thing in a card that holds several. */
export function Part({ title, id, note, children }: { title: string; id?: string; note?: string; children: ReactNode }) {
  return (
    <section className="kindof">
      <h3 id={id} tabIndex={-1}>{title}</h3>
      {note && <p className="small soft">{note}</p>}
      {children}
    </section>
  );
}

/** So many rows stand there before the rest is asked for. */
const FEW = 3;

/** The rows of a part. `leaving` is told when one is to be ended, for its neighbour may only be found while it stands there;
    what it gives takes the row off, once Nora said that it is over, and hands the keyboard on. */
export function Rows<T extends { id: string }>({ of, children }: { of: T[]; children: (one: T, leaving: () => () => void) => ReactNode }) {
  const [all, setAll] = useState(false);
  const [gone, setGone] = useState<ReadonlySet<string>>(new Set());
  const list = useRef<HTMLUListElement>(null);
  // An authenticator app that is set up again has the id it had, so one is hidden only until a list came without it.
  useEffect(() => setGone((was) => { const still = [...was].filter((id) => of.some((one) => one.id === id)); return still.length === was.size ? was : new Set(still); }), [of]);
  const there = of.filter((one) => !gone.has(one.id)), shown = all ? there : there.slice(0, FEW);
  const leaving = (id: string, at: number) => {
    const next = list.current?.children[at + 1]?.querySelector("button"), title = list.current?.closest("section")?.querySelector("h3");
    return () => {
      flushSync(() => setGone((was) => new Set(was).add(id)));
      settle(next?.isConnected ? next : title);
    };
  };
  const turn = () => {
    flushSync(() => setAll(!all));
    if (!all) list.current?.children[FEW]?.querySelector("button")?.focus();
  };
  return (
    <>
      <ul className="rows" ref={list}>{shown.map((one, at) => <li key={one.id}>{children(one, () => leaving(one.id, at))}</li>)}</ul>
      {there.length > FEW && <Button variant="ghost" size="sm" aria-expanded={all} onClick={turn}>{all ? t("you.showFewer") : tn("you.showAll", there.length)}</Button>}
    </>
  );
}

/** `useActHere` for things that stand beside each other: `under` holds those under way, each until its own answer. */
export function useEachHere(why?: Parameters<typeof useActHere>[0]) {
  const { act, failure } = useActHere(why);
  const [under, setUnder] = useState<ReadonlySet<string>>(new Set());
  const each = async (id: string, work: Parameters<typeof act>[0]) => {
    setUnder((was) => new Set(was).add(id));
    const done = await act(work);
    setUnder((was) => new Set([...was].filter((one) => one !== id)));
    return done;
  };
  return { each, under, failure };
}

/** Asks once more, with the keyboard on the answer that changes nothing. */
export function Ask({ note, yes, no, busy, onYes, onNo }: { note: string; yes: string; no: string; busy: boolean; onYes: () => void; onNo: () => void }) {
  return (
    <div className="leave swap" role="alert">
      <p className="small">{note}</p>
      <div>
        <Button variant="destructive" size="sm" disabled={busy} onClick={onYes}>{yes}</Button>
        <Button variant="ghost" size="sm" autoFocus disabled={busy} onClick={onNo}>{no}</Button>
      </div>
    </div>
  );
}
