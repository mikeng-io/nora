// Where something comes from, to be read as it was seen: what somebody said, what they sent, and what Nora made of it.
import { useQuery } from "@tanstack/react-query";
import { Image, Link2 } from "lucide-react";
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";
import { addresses } from "../conversation/lines";
import { Brand } from "../gate/Brand";
import { t } from "../i18n";
import { Avatar, useNames } from "../shell/people";
import { useRoomName } from "../shell/rooms";
import { age, calendarDay, clock, hourMinute } from "../time";
import type { Noted } from "./called";
import { Note } from "./Note";

export type Seen = {
  id: string;
  /** In somebody's own words, something they sent, or one plain sentence. */
  as: "said" | "sent" | "told";
  /** Whose it is; `nora` for what she said or made of it herself, and null for somebody she cannot name. */
  by: Schemas["PersonRef"] | "nora" | null;
  text: string | null;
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
  const [all, setAll] = useState(false);
  // One without words that is no picture would be an empty row.
  const rows = seen.filter((s) => s.text || s.as === "sent").sort((a, b) => (talked ? ms(a) - ms(b) : ms(b) - ms(a)) || 0);
  const groups: Seen[][] = [];
  for (const s of all ? rows : rows.slice(0, few)) {
    const last = groups.at(-1);
    if (last && together(last[0]!, s)) last.push(s); else groups.push([s]);
  }
  return (
    <>
      <ol className="seen">{groups.map((g) => <Group key={g[0]!.id} group={g} talked={talked} open={open} />)}</ol>
      {rows.length > few && <button className="b sm seen-all" aria-expanded={all} onClick={() => setAll(!all)}>{all ? t("seen.fewer") : t("seen.all", { count: rows.length })}</button>}
      {(all || rows.length <= few) && children}
    </>
  );
}

function Group({ group, talked, open }: { group: Seen[]; talked: boolean; open: ((id: string) => void) | undefined }) {
  const names = useNames(), { as, by, room, at } = group[0]!;
  return (
    <li className={by === "nora" ? "seer hers" : "seer"} data-as={as}>
      {by === "nora" ? <img className="nv" src={emblem} alt="" /> : by ? <Avatar person={by} /> : <span className="av" aria-hidden="true" />}
      <div>
        {as !== "told" && (
          <p className="from small soft">
            <b>{by === "nora" ? "Nora" : by ? names([by]) : t("graph.somebody")}</b>
            {room && <Where room={room} />}
            {at && <span>{talked ? hourMinute(Date.parse(at)) : clock(at)}</span>}
          </p>
        )}
        {group.map((s) => <Piece key={s.id} seen={s} open={open} />)}
      </div>
    </li>
  );
}

function Where({ room }: { room: Schemas["RoomRef"] }) {
  const roomName = useRoomName();
  const platform = useQuery(q.rooms).data?.payload?.items.find((r) => r.id === room.id)?.platform;
  return <span className="in-room">{platform && <Brand of={platform} />}{roomName(room)}</span>;
}

function Piece({ seen: s, open }: { seen: Seen; open: ((id: string) => void) | undefined }) {
  const words = s.as === "said" ? <Linked text={s.text!} plain={!!open} />
    : s.as === "sent" ? <span className="sent"><Image className="i" aria-hidden="true" /><span>{s.text ?? t("seen.picture")}</span></span>
    : <span className={s.gone ? "gone" : undefined}>{s.text}</span>;
  const below = s.as === "told" && (s.below ?? (s.at && (s.guess ? age(s.at) : clock(s.at))));
  const tags = (s.guess || s.disputed) && <>{s.guess && <span className="tag">{t("tag.guess")}</span>}{s.disputed && <span className="tag">{t("tag.disputed")}</span>}</>;
  return (
    <div className="piece">
      {open && <i className="gpin" data-pin={s.id} />}
      {open ? <button className="bub" onClick={() => open(s.id)}><span className="cutoff">{words}</span></button>
        : s.as === "told" ? <p className="bub">{words}</p> : <Long>{words}</Long>}
      {(below || tags) && <p className="small soft">{tags}{below && <span>{below}</span>}</p>}
      {!open && s.note && s.text && <Note note={s.note} name={s.text} folded />}
    </div>
  );
}

/** Words in full up to a few lines; whether there are more can only be told once they are laid out. */
function Long({ children }: { children: ReactNode }) {
  const box = useRef<HTMLSpanElement>(null);
  const [open, setOpen] = useState(false), [cut, setCut] = useState(false);
  useLayoutEffect(() => {
    if (open) return;
    const el = box.current!, look = () => setCut(el.scrollHeight > el.clientHeight + 1), seen = new ResizeObserver(look);
    look();
    seen.observe(el);
    return () => seen.disconnect();
  }, [open, children]);
  return (
    <div className="bub">
      <span ref={box} className={open ? undefined : "cutoff"}>{children}</span>
      {(cut || open) && <button className="more-of" aria-expanded={open} onClick={() => setOpen(!open)}>{t(open ? "seen.less" : "seen.more")}</button>}
    </div>
  );
}

/** What was said, with each web address in it as the site it leads to. `plain` where the words are a button themselves. */
function Linked({ text, plain }: { text: string; plain: boolean }) {
  return addresses(text).map((part, i) => {
    if (!part.address) return part.text;
    const site = <><Link2 className="i" aria-hidden="true" />{new URL(part.text).hostname.replace(/^www\./, "")}</>;
    return plain ? <span key={i} className="site">{site}</span> : <a key={i} className="site" href={part.text} title={part.text} target="_blank" rel="noreferrer noopener">{site}</a>;
  });
}
