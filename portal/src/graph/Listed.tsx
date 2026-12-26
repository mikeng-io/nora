import { Search, X } from "lucide-react";
import { useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import type { HoldingKind } from "../api/holdings";
import { t, tn } from "../i18n";
import { Glaze } from "../shell/Glaze";
import { matching } from "../shell/records";
import { FacePick } from "../shell/FacePick";
import { Avatars } from "../shell/people";
import { useMe } from "../shell/session";
import { beyond } from "../threads/called";
import { calendarDay, dayHeading, dayLabel, hourMinute } from "../time";
import { FARTHEST, type Held } from "./holdings";
import { Mark } from "./Mark";
import { DAY, NORA, type Knot } from "./model";
import { mute, noted, quoted, useRowWords, Words, wordsOf } from "./words";

const PAGE = 60;
/** How long a search rests before it looks further back, in ms. */
const RESTS = 400;
export const KINDS = ["intention", "claim", "aggregate", "item"] as const satisfies readonly HoldingKind[];

/** Everything in the picture as a list, newest first and day by day, for whoever would rather read, search or listen. */
export function Listed({ held, kinds, open, who, pick, close }: { held: Held; kinds: readonly HoldingKind[]; open: (k: Knot) => void; /** Whose rows alone are looked at, if anybody's. */ who: string | undefined; pick: (who: string | null) => void; /** Missing when there is no picture to go back to. */ close?: () => void }) {
  const graph = held.graph.use(), came = useDeferredValue(held.came.use()), back = held.back.use();
  const [kind, setKind] = useState<HoldingKind | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const [text, setText] = useState("");
  const [most, setMost] = useState(PAGE);
  const words = useRowWords(), me = useMe()?.person;
  const there = useMemo(() => graph.knots.filter((k) => !k.faint && !mute(k)).reverse(), [graph, came]); // eslint-disable-line react-hooks/exhaustive-deps
  const rows = useMemo(() => there.filter((k) => !kind || k.row.kind === kind), [there, kind]);
  const found = useMemo(() => {
    if (!text.trim()) return rows;
    // A note is found by all it says, not only by its name, and a row whose words are not here yet by whom it is about.
    return matching(rows.map((k) => ({ k, name: k.read ? wordsOf(k) : "", note: [k.row.summary, k.row.text, ...k.row.people.map((p) => p.name)].filter(Boolean).join(" ") })), text).map((r) => r.k);
  }, [rows, text, text && came]); // eslint-disable-line react-hooks/exhaustive-deps
  const days = useMemo(() => {
    const by = new Map<number, Knot[]>();
    for (const k of found.slice(0, most)) { const day = calendarDay(graph.zero + k.t * DAY); by.set(day, [...(by.get(day) ?? []), k]); }
    return [...by];
  }, [found, most, graph.zero]);
  // Whoever has the list is about to search in it.
  useEffect(() => held.hers(), [held]);
  // The next ones, too, so they are there when one gets to them.
  useEffect(() => held.say(found.slice(0, most + PAGE)), [held, found, most]);
  const none = found.length === 0, end = graph.since <= -FARTHEST, reaches = dayLabel(graph.zero + graph.since * DAY);
  /** Whether some of her own sentences are still on their way, which a search may yet find. */
  const unread = useMemo(() => !!text.trim() && rows.some((k) => !k.read && (k.row.kind === "claim" || k.row.kind === "intention")), [rows, text, text && came]), waits = none && unread; // eslint-disable-line react-hooks/exhaustive-deps
  // Where nothing is found in what was read, it looks further back by itself, a part at a time, as far as there is anything: once whoever writes rests.
  const looked = useRef<string>(undefined);
  useEffect(() => {
    if (!none || waits || end || back) return;
    if (looked.current === text) return held.earlier(graph.since);
    const soon = setTimeout(() => { looked.current = text; held.earlier(graph.since); }, RESTS);
    return () => clearTimeout(soon);
  }, [held, none, waits, end, back, graph.since, text]);
  // Where the search box does not take the keyboard by itself, the list does: what had it is hidden behind the list.
  const [writes] = useState(() => !!close && matchMedia("(hover: hover)").matches);
  useEffect(() => { if (close && !writes) heading.current?.focus(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const faces = graph.lanes.flatMap(({ by }) => { const p = by === me?.id ? me : by && by !== NORA ? graph.people.get(by) : undefined; return p ? [p] : []; });
  return (
    <Glaze className="glist" role="region" aria-label={t("graph.list")} onKeyDown={(e: React.KeyboardEvent) => { if (e.key === "Escape" && close) (e.stopPropagation(), close()); }}>
      <div className="glisth">
        <h2 ref={heading} tabIndex={-1}>{t("graph.list")}</h2>
        {close && <button className="ib" onClick={close} aria-label={t("graph.closeList")}><X className="i" aria-hidden="true" /></button>}
      </div>
      {!close && <p className="soft" role="status">{t("graph.cannotDraw")}</p>}
      <div className="search">
        <Search className="i" aria-hidden="true" />
        <input className="input" autoFocus={writes} aria-label={t("graph.search")} aria-describedby="glistpart" placeholder={t("graph.search")} value={text} onChange={(e) => (setText(e.target.value), setMost(PAGE))} />
      </div>
      <div className="gkinds" role="group" aria-label={t("graph.kinds")}>
        {kinds.map((k) => <button key={k} className="chip" aria-pressed={kind === k} onClick={() => (setKind(kind === k ? null : k), setMost(PAGE))}><Mark kind={k} />{t(`graph.kind.${k}`)}</button>)}
      </div>
      <FacePick faces={faces} who={who} pick={pick} label={t("graph.people")} />
      <p className="small soft" id="glistpart">{[t("graph.listPart"), ...(end ? [] : [t("graph.listSince", { day: reaches })])].join(t("join.sentences"))}</p>
      {days.map(([day, those]) => (
        <section key={day}>
          <h3>{dayHeading(graph.zero + those[0]!.t * DAY)}</h3>
          <ul className="list">
            {those.map((k) => {
              const { row: r } = k, says = k.read && noted(r) && r.text ? beyond(r, wordsOf(k))[0] : null;
              return (
                <li key={r.id}>
                  <button className="li" onClick={() => open(k)}>
                    <Mark kind={r.kind} row={r} />
                    <div>
                      <span className={quoted(k) ? "quoted" : undefined}><Words k={k} /></span>
                      {says && <p className="gsays soft">{says}</p>}
                      <div className="small soft">{[words.what(r), words.ended(r) ?? (r.at && hourMinute(Date.parse(r.at))), r.room?.name].filter(Boolean).join(" · ")}</div>
                    </div>
                    {noted(r) && r.people.length > 0 && <Avatars people={r.people} />}
                  </button>
                </li>
              );
            })}
          </ul>
        </section>
      ))}
      <p className="small soft" role="status">{none && (!end || text.trim()) && (end && !waits ? t(graph.whole ? "graph.nothingFound" : "graph.partly") : back ? t("graph.nothingYet") : waits ? t("graph.stillReading") : t("graph.nothingSince", { day: reaches }))}</p>
      {found.length > most ? <button className="b sm" onClick={() => setMost(most + PAGE)}>{tn("graph.more", found.length - most)}</button>
        : !end && <button className="b sm" aria-disabled={back} onClick={() => held.earlier(graph.since)}>{t(back && !none ? "graph.readingOlder" : "graph.older")}</button>}
    </Glaze>
  );
}
