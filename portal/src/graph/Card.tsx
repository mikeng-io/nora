// What the row under a hand says, beside it: what it is, by its name and in a sentence, whose it is, how sure she is and what it hangs together with.
import { useLayoutEffect, useMemo, useRef } from "react";
import { t, tn } from "../i18n";
import { Avatars } from "../shell/people";
import { beyond } from "../threads/called";
import { Copy, Length } from "../threads/sent";
import { ratioOf } from "../pictures/data";
import { LINES } from "../api/holdings";
import { headOf, type Box } from "./head";
import { Mark } from "./Mark";
import type { Knot } from "./model";
import type { Scene } from "./scene";
import { wayTo } from "./story";
import { noted, quoted, useRowWords, Words, wordsOf } from "./words";

/** How far from its row the card stands, how wide it may be, and how narrow, in px. */
const OFF = 20, WIDE = 320, NARROW = 200;
/** How far from the heading it stays, in px. */
const GAP = 10;

/** Where a card may stand so that the heading can still be read: where it would, else above the heading, else beside it. Where neither has room there is no place for it. */
export function clearOf(head: Box | null, [left, top]: readonly [number, number], [wide, high]: readonly [number, number], end: number, least: number): [number, number] | null {
  if (!head || left >= head.right || left + wide <= head.left || top >= head.bottom || top + high <= head.top) return [left, top];
  const above = head.top - high - GAP;
  return above >= least ? [left, above] : head.right + GAP + wide <= end ? [head.right + GAP, top] : null;
}

/** What a row rests on and what came of it: messages under it, which are counted only when every row on the way to them is there, notes over it, and the matters it is part of. */
export function tiesOf(k: Knot) {
  const under = wayTo(k, "before", 400).knots, over = wayTo(k, "after", 160).knots;
  const there = new Set([k, ...under].map((o) => o.row.id));
  const all = [k, ...under].every(({ row: { lines } }) => lines.length < LINES && lines.every((l) => l.type === "closed_by" || there.has(l.to)));
  return {
    said: all ? under.filter((o) => o.row.form === "message").length : 0,
    notes: over.filter((o) => noted(o.row)).length,
    matters: over.filter((o) => o.matter),
  };
}

/** The same in words, without what is not there. */
export function useTies(k: Knot, came: number): string[] {
  const { said, notes, matters } = useMemo(() => tiesOf(k), [k, came, k.before.length, k.after.length]); // eslint-disable-line react-hooks/exhaustive-deps
  return [
    said > 0 && k.row.form !== "exchange" ? tn("graph.restsOn", said) : null,
    matters.length ? t("graph.partOf", { what: wordsOf(matters[0]!) }) : notes > 0 ? tn("graph.ledTo", notes) : null,
  ].filter((w) => w !== null);
}

export function Card({ knot: k, came, aside, scene: s, onScene }: { knot: Knot; came: number; /** Whether it was pointed at by its name, which the card must not lie on. */ aside: boolean; scene: Scene; onScene: (place: ((s: Scene) => void) | null) => void }) {
  const words = useRowWords(), box = useRef<HTMLDivElement>(null), ties = useTies(k, came), r = k.row;
  useLayoutEffect(() => {
    box.current!.style.maxWidth = "";
    const place = (s: Scene) => {
      const el = box.current!, [x, y] = s.see(k.t, k.y, k.z), [width, height] = s.size, { left, right, top, bottom } = s.room;
      const high = el.offsetHeight, flips = x + OFF + WIDE > width - right && x - OFF - WIDE > left;
      const from = Math.min(Math.max(x + (flips ? -OFF - el.offsetWidth : OFF), left + 8), width - right - el.offsetWidth - 8);
      const would = aside ? [width - right - el.offsetWidth - 16, top] as const : [from, Math.min(Math.max(top - 6, y - 30), height - bottom - high + 20)] as const;
      const head = headOf(el.parentElement), end = width - right - 8;
      let at = clearOf(head, would, [el.offsetWidth, high], end, top - 6);
      // Beside the heading there may still be room for a narrower one. It stays so for this row.
      const room = head ? end - head.right - GAP : 0;
      if (!at && room >= NARROW) {
        el.style.maxWidth = `${room}px`;
        at = [head!.right + GAP, Math.max(top - 6, Math.min(would[1], height - bottom - el.offsetHeight + 20))];
      }
      if (at) el.style.transform = `translate(${at[0].toFixed(1)}px, ${at[1].toFixed(1)}px)`;
      // Beside a row that left the free part of the page there is nothing to say.
      el.style.visibility = at && (aside || (x >= left && x <= width - right && y >= 0 && y <= height - bottom + 40)) ? "" : "hidden";
    };
    place(s);
    onScene(place);
    return () => onScene(null);
  }, [k, s, onScene, came, aside]);
  const says = noted(r) && k.read && r.text ? beyond(r, wordsOf(k))[0] : null;
  // A conversation is of those who spoke in it, as far as that was read.
  const people = r.people.length ? r.people : [...new Map(k.before.flatMap((l) => l.from.row.people.filter((p) => p.id === l.from.row.by)).map((p) => [p.id, p])).values()];
  const picture = r.attached.find((thing) => thing.picture)?.picture;
  const how = noted(r) ? words.sure(r) : null, when = [words.when(r), words.ended(r)].filter(Boolean).join(" · ");
  return (
    <div className="ghover" ref={box} aria-hidden="true">
      <p className="ghwhat"><Mark kind={r.kind} row={r} /><span>{words.what(r)}</span>{people.length > 0 && <Avatars people={people} />}</p>
      <p className={quoted(k) ? "ghwords quoted" : "ghwords"}><Words k={k} /></p>
      {picture && <span className="ghpic" style={{ "--r": ratioOf(picture) } as React.CSSProperties}><Copy key={picture.id} picture={picture} /><Length picture={picture} /></span>}
      {says && <p className="ghsays soft">{says}</p>}
      <p className="small soft">{when}</p>
      {(how || ties.length > 0) && <ul className="ghties">{[how, ...ties].filter(Boolean).map((w) => <li key={w}>{w}</li>)}</ul>}
    </div>
  );
}
