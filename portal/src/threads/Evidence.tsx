// Where something comes from, to be read as it was seen: what somebody said, what they sent, and what Nora made of it.
import { use, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import type { Schemas } from "../api/client";
import { t } from "../i18n";
import { Avatar, useNames } from "../shell/people";
import { age, calendarDay, clock, hourMinute } from "../time";
import type { Noted } from "./called";
import { Lit, Where } from "./Facts";
import { Linked } from "./Linked";
import { Note } from "./Note";
import { Sent, Shots, shotsOf, useLarge, type SentWith, type Shot } from "./sent";

export type Seen = {
  id: string;
  /** In somebody's own words or something they sent, or one plain sentence. */
  as: "said" | "told";
  /** Whose it is; `nora` for what she said or made of it herself, and null for somebody she cannot name. */
  by: Schemas["PersonRef"] | "nora" | null;
  text: string | null;
  /** What came with it. */
  sent?: readonly SentWith[] | undefined;
  at: string | null;
  room?: Schemas["RoomRef"] | null;
  /** The note behind a sentence of hers that is called by its name. */
  note?: Noted;
  guess?: boolean; gone?: boolean; disputed?: boolean;
  /** What stands below a sentence in place of when it was. */
  below?: string;
};

const FEW = 3;
const ms = ({ at }: Seen) => Date.parse(at ?? "") || -Infinity;
const whose = ({ by }: Seen) => (typeof by === "string" ? by : by?.id);
const together = (a: Seen, b: Seen) =>
  a.as !== "told" && b.as !== "told" && whose(a) === whose(b) && a.room?.id === b.room?.id && (a.at === b.at || (!!a.at && !!b.at && calendarDay(ms(a)) === calendarDay(ms(b))));

/** The newest first, or as it was `talked`, a few of them until all are asked for. What one person said in a row stands together, and in a talk, whose day stands above it, with the hour alone. `open` leads from each to its own place, and then its thread in the picture ends at it. */
export function Evidence({ seen, talked = false, few = FEW, open, children }: { seen: Seen[]; talked?: boolean; few?: number; open?: (id: string) => void; /** What is said once everything is shown. */ children?: ReactNode }) {
  const [all, setAll] = useState(false), [large, shown] = useLarge();
  // One without words that nothing came with would be an empty row.
  const rows = seen.filter((s) => s.text || s.sent?.length).sort((a, b) => (talked ? ms(a) - ms(b) : ms(b) - ms(a)) || 0);
  const groups: Seen[][] = [];
  for (const s of all ? rows : rows.slice(0, few)) {
    const last = groups.at(-1);
    if (last && together(last[0]!, s)) last.push(s); else groups.push([s]);
  }
  return (
    <>
      {/* Called by its oldest, which stays when the same person says more. */}
      <ol className="seen">{groups.map((g) => <Group key={(talked ? g[0]! : g.at(-1)!).id} group={g} talked={talked} open={open} large={large} />)}</ol>
      {shown}
      {rows.length > few && <button className="b sm seen-all" aria-expanded={all} onClick={() => setAll(!all)}>{all ? t("seen.fewer") : t("seen.all", { count: rows.length })}</button>}
      {(all || rows.length <= few) && children}
    </>
  );
}

type OpenLarge = ReturnType<typeof useLarge>[0];

function Group({ group, talked, open, large }: { group: Seen[]; talked: boolean; open: ((id: string) => void) | undefined; large: OpenLarge }) {
  const names = useNames(), { as, by, room, at } = group[0]!;
  // Those of one person in a row are turned through together.
  const shots = group.map((s) => shotsOf(s.id, s.sent ?? [], { by, room: s.room, at: s.at }));
  return (
    <li className={by === "nora" ? "seer hers" : "seer"} data-as={as}>
      {by === "nora" ? <img className="nv" src={emblem} alt="" /> : by ? <Avatar person={by} /> : <span className="av" aria-hidden="true" />}
      <div>
        {as !== "told" && (
          <p className="from small soft">
            <b>{by === "nora" ? "Nora" : by ? names([by]) : t("graph.somebody")}</b>
            {room && <Where room={room} />}
            {at && <time dateTime={at}>{talked ? hourMinute(Date.parse(at)) : clock(at)}</time>}
          </p>
        )}
        {group.map((s, i) => <Piece key={s.id} seen={s} open={open} shots={shots[i]!} large={(key, from) => large(shots.flat(), key, from)} />)}
      </div>
    </li>
  );
}

function Piece({ seen: s, open, shots, large }: { seen: Seen; open: ((id: string) => void) | undefined; shots: Shot[]; large: (key: string, from: HTMLElement) => void }) {
  // A picture stands for itself, or its sender would seem to have said what Nora sees in it. Only the way to its row needs some words.
  const lines = (s.sent ?? []).filter((thing) => !thing.picture || (!s.text && !!open));
  const words = s.as === "said" ? s.text && <Linked text={s.text} plain={!!open} /> : <span className={s.gone ? "gone" : undefined}>{s.text}</span>;
  const things = !!lines.length && <Sent things={lines} />;
  const below = s.as === "told" && (s.below ?? (s.at && (s.guess ? age(s.at) : clock(s.at))));
  const tags = (s.guess || s.disputed) && <>{s.guess && <span className="tag">{t("tag.guess")}</span>}{s.disputed && <span className="tag">{t("tag.disputed")}</span>}</>;
  const { id: lit, light } = use(Lit);
  return (
    <div className="piece" data-lit={lit === s.id || undefined} onPointerEnter={() => light(s.id)} onPointerLeave={() => light(null)}>
      {open && <i className="gpin" data-pin={s.id} />}
      {open ? <button className="bub" data-sent={!words || undefined} onClick={() => open(s.id)}>{words && <span className="cutoff">{words}</span>}{things}</button>
        : s.as === "told" ? <p className="bub">{words}</p> : (words || things) && <Long things={things}>{words}</Long>}
      <Shots shots={shots} open={large} />
      {(below || tags) && <p className="small soft">{tags}{below && <span>{below}</span>}</p>}
      {!open && s.note && s.text && <Note note={s.note} name={s.text} folded />}
    </div>
  );
}

/** Words in full up to a few lines; whether there are more can only be told once they are laid out. */
function Long({ children, things }: { children: ReactNode; things: ReactNode }) {
  const box = useRef<HTMLSpanElement>(null);
  const [open, setOpen] = useState(false), [cut, setCut] = useState(false);
  useLayoutEffect(() => {
    if (open) return;
    const el = box.current;
    if (!el) return;
    const look = () => setCut(el.scrollHeight > el.clientHeight + 1), seen = new ResizeObserver(look);
    look();
    seen.observe(el);
    return () => seen.disconnect();
  }, [open, children]);
  return (
    <div className="bub" data-sent={!children || undefined}>
      {children && <span ref={box} className={open ? undefined : "cutoff"}>{children}</span>}
      {(cut || open) && <button className="more-of" aria-expanded={open} onClick={() => setOpen(!open)}>{t(open ? "seen.less" : "seen.more")}</button>}
      {things}
    </div>
  );
}
