import { Tooltip as Tips } from "@base-ui/react/tooltip";
import { KeyRound, Slash, X } from "lucide-react";
import { Fragment, memo, useCallback, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactNode } from "react";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@portal/ui/tooltip";
import { readable, type Place, type Somebody, type Statement } from "../api/managed";
import { Brand } from "../gate/Brand";
import { listed, parts, t, type MessageKey } from "../i18n";
import { Avatar, hue, useNames } from "../shell/people";
import { calledRoom } from "../shell/rooms";
import { above, allows, denied, effective, given, looksAfter, pending, states, type Given, type Stands, type Who } from "./access";
import { letIn, spots } from "./there";

export const GIVEN: Record<Given, MessageKey> = {
  talk: "manage.given.talk", speak: "manage.given.speak", look: "manage.given.look", mute: "manage.only.speak", blind: "manage.only.view", none: "manage.given.none", shut: "manage.given.shut",
};
/** A place by its name, which not every one of them has. */
export const nameOf = (place: Place) => place.name ?? t(place.kind === "room" ? "room.unnamed" : place.kind === "instance" ? "manage.instance" : "manage.unnamedPlace");
/** How a place is called where it stands for all that is in it. */
export const called = (place: Place) => (place.kind === "room" ? nameOf(place) : t("manage.allOf", { place: nameOf(place) }));
/** The same, a room with the server it is in. */
export const told = (places: Place[], place: Place) => (place.kind === "room" ? calledRoom({ name: place.name, server: places.find((p) => p.id === place.parent && p.kind === "space")?.name ?? null }) : called(place));
/** What somebody looks after of what is shown, by name: the group, the instance it is in, or both. */
export const keptBy = (stands: Stands, who: Who, places: Place[], unit: Place) => listed([unit, ...places.filter((p) => p.kind === "instance" && p.id !== unit.id)].filter((p) => looksAfter(stands, who, places, p)).map(nameOf));
/** The deny of one thing that stands beside an allow of the other, in words. */
export function partly(own: Statement[]) {
  const [one] = denied(own);
  return !!one && allows(given(own)) && t(one === "speak" ? "manage.only.speak" : "manage.only.view");
}
/** What stands on one place, in words. */
const inWords = (own: Statement[]) => parts([given(own) !== "none" && t(GIVEN[given(own)]), partly(own)]);
/** What stands on the places around one, nearest first, in words. */
export const around = (stands: Stands, who: Who, places: Place[], place: Place) =>
  above(places, place).flatMap((by) => {
    const own = talking(stands(who, by.id));
    return own.length ? [parts([t("manage.over", { what: inWords(own), place: nameOf(by) }), notYet(own)])] : [];
  });

/** Whether something was given here that is denied for all of a place around it: it stands and has no effect. */
export const held = (own: Statement[], wide: Statement[]) => denied(wide).some((action) => states(own, action));
const talking = (own: Statement[]) => own.filter((s) => s.action === "speak" || s.action === "view");
const waits = (own: Statement[]) => own.some((s) => !s.in_force);
/** That something here is not in force yet, in words. */
export const notYet = (own: Statement[]) => { const what = pending(own); return !!what && t(NOT_YET[what]); };
const NOT_YET = { all: "manage.notYet", speak: "manage.notYet.speak", view: "manage.notYet.view" } as const;
/** What stands on the room itself, and what all that was given or denied for the places around it comes to. */
type Cell = { own: Statement[]; here: Given; wide: Statement[]; over: Given; says: string };

/** Everyone in a unit against every room of it, with what was given. A knot is given in that room; a line runs through all the rooms of a place it was given for, and is cut where a deny stands on all of it. */
export function Board({ stands, people, anyone, unit, rooms, places, open, onOpen, children }: {
  stands: Stands; people: Somebody[]; anyone: boolean; unit: Place; rooms: Place[]; places: Place[]; open: Who | null; onOpen: (who: Who | null) => void; children: (who: Who) => ReactNode;
}) {
  const box = useRef<HTMLDivElement>(null), pressed = useRef<{ row: Element; top: number } | null>(null);
  // Another row above may close with this, and the one that was pressed has to stay where it was pressed.
  const press = useCallback((who: Who | null, row: Element) => { pressed.current = { row, top: row.getBoundingClientRect().top }; onOpen(who); }, [onOpen]);
  useLayoutEffect(() => {
    const was = pressed.current, moved = () => was!.row.getBoundingClientRect().top - was!.top;
    pressed.current = null;
    if (!was) return;
    box.current!.scrollTop += moved();
    const rest = moved();
    if (rest) window.scrollBy({ top: rest, behavior: "instant" });
    if (open !== null) show(box.current!, was.row);
  }, [open]);
  // One small window for all the cells: what the one under the pointer or the keyboard says, in words.
  const [tip] = useState(() => Tips.createHandle());
  const servers = groups(rooms, places), row = { stands, unit, rooms, places, tip, onOpen: press };
  return (
    <div className="reachw" ref={box}>
      <TooltipProvider delay={150}>
      <table className="reach" style={{ "--n": rooms.length } as CSSProperties} onKeyDown={walk}>
        <caption className="sr">{parts([t("manage.people"), nameOf(unit)])}</caption>
        <colgroup><col />{rooms.map((r) => <col key={r.id} className="per" />)}</colgroup>
        <thead>
          {servers.some((g) => g.server) && (
            <tr className="servers">
              <td />
              {servers.map((g) => (g.server ? <th key={g.rooms[0]!.id} scope="colgroup" colSpan={g.rooms.length} title={nameOf(g.server)}><span>{nameOf(g.server)}</span></th> : <td key={g.rooms[0]!.id} colSpan={g.rooms.length} />))}
            </tr>
          )}
          <tr>
            <th scope="col"><span className="sr">{t("manage.people")}</span></th>
            {rooms.map((r) => <th key={r.id} scope="col" title={told(places, r)}>{r.platform && <Brand of={r.platform} />}<span>{called(r)}</span></th>)}
          </tr>
        </thead>
        <tbody>
          {[...people, ...(anyone ? [null] : [])].map((member) => {
            const who = member?.id ?? "anyone";
            return (
              <Fragment key={who}>
                <Row {...row} member={member} open={open === who} />
                {open === who && <tr className="opened"><td colSpan={rooms.length + 1}>{children(who)}</td></tr>}
              </Fragment>
            );
          })}
        </tbody>
      </table>
      </TooltipProvider>
      <Tooltip handle={tip}>{({ payload }) => <TooltipContent>{payload as string}</TooltipContent>}</Tooltip>
    </div>
  );
}

const STEPS: Partial<Record<string, [down: number, right: number]>> = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] };
/** From a name the arrows lead into its cells and between them, so that the keyboard reaches each without a stop at every one. */
function walk(e: KeyboardEvent<HTMLTableElement>) {
  const at = (e.target as Element).closest("th, td"), row = at?.parentElement, step = STEPS[e.key];
  if (!step || !row?.classList.contains("soul")) return;
  const [down, right] = step, column = [...row.children].indexOf(at!), rows = [...e.currentTarget.querySelectorAll("tr.soul")];
  // In the column of names up and down move the page, as anywhere.
  const to = (down && !column) ? undefined : rows[rows.indexOf(row) + down]?.children[column + right];
  if (!to) return;
  e.preventDefault();
  (column + right ? (to as HTMLElement) : to.querySelector("button")!).focus();
}

/** So much of an opened person is brought into sight, in px. */
const ENOUGH = 240;
/** Brings the beginning of an opened person into sight, as far as their row stays there too. */
function show(box: HTMLElement, row: Element) {
  const around = box.getBoundingClientRect(), panel = row.nextElementSibling!.getBoundingClientRect();
  const missing = Math.min(ENOUGH, panel.height) - (Math.min(around.bottom, innerHeight) - panel.top);
  const free = row.getBoundingClientRect().top - Math.max(0, around.top + box.querySelector("thead")!.offsetHeight);
  const by = Math.min(missing, free), inBox = Math.min(by, box.scrollHeight - box.clientHeight - box.scrollTop);
  if (by <= 0) return;
  const behavior = matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth";
  box.scrollBy({ top: inBox, behavior });
  if (by > inBox) window.scrollBy({ top: by - inBox, behavior });
}

/** Everybody's row but that of the one that changes stays as it is drawn. Without a member it is that of anyone at all. */
const Row = memo(function Row({ member, stands, unit, rooms, places, tip, open, onOpen }: { member: Somebody | null; stands: Stands; unit: Place; rooms: Place[]; places: Place[]; tip: Tip; open: boolean; onOpen: (who: Who | null, row: Element) => void }) {
  const names = useNames(), who = member?.id ?? "anyone";
  const cells = rooms.map((room): Cell => {
    const own = talking(stands(who, room.id)), wide = above(places, room).flatMap((by) => talking(stands(who, by.id)));
    return { own, here: given(own), wide, over: given(wide), says: parts([inWords(own), notYet(own), ...around(stands, who, places, room)]) || t("manage.given.none") };
  });
  const keeps = member && keptBy(stands, who, places, unit);
  // Opened, all of it is said in full right below.
  const where = member && !member.suspended && rooms.length > 0 ? sum(stands, member, places) : null;
  return (
    <tr className={member ? "soul" : "soul any"} data-open={open || undefined} style={member ? ({ "--h": hue(member.id) } as CSSProperties) : undefined} onClick={(e) => onOpen(open ? null : who, e.currentTarget)}>
      <th scope="row">
        <button type="button" aria-expanded={open}>
          {member ? <Avatar person={member} /> : <span className="av none" aria-hidden="true" />}
          <span>
            <b>{member ? names([member]) : t("manage.anyone")}{keeps && <KeyRound className="i" aria-label={t("manage.keeps", { unit: keeps })} />}</b>
            <span className="small soft" title={where?.all}>{!member ? t("manage.anyoneNote") : member.suspended ? t("manage.suspended") : !open && where?.short}</span>
          </span>
        </button>
      </th>
      <Knots rooms={rooms} places={places} cells={cells} tip={tip} />
    </tr>
  );
});

type Tip = ReturnType<typeof Tips.createHandle>;
function Knots({ rooms, places, cells, tip }: { rooms: Place[]; places: Place[]; cells: Cell[]; tip: Tip }) {
  return rooms.map((r, i) => {
    const { own, here, wide, over, says } = cells[i]!, cut = denied(wide), beneath = held(own, wide);
    return (
      <TooltipTrigger key={r.id} handle={tip} payload={`${told(places, r)}: ${says}`} render={<td tabIndex={-1} data-given={here} data-over={over} data-cut={cut.length || undefined} data-beneath={beneath || undefined} data-partly={(allows(here) && denied(own).length > 0) || undefined} data-pending={waits(own) || undefined} />}>
        {i === 0 && <Line cells={cells} />}
        <i aria-hidden="true">{here === "shut" ? <X className="i" /> : (here === "mute" || here === "blind") && <Slash className="i" />}</i>
        <span className="sr">{says}</span>
      </TooltipTrigger>
    );
  });
}

/** Height the line hangs at, in a box 100 wide for each room. */
const TAUT = 28, SLACK = 40;

/** Each room has its own stretch, from half way to the room before to half way to the next, so one that stands alone has its line too. All that look the same are one path. */
function Line({ cells }: { cells: Cell[] }) {
  const y = (c: Cell) => (c.here === "none" && !allows(c.over) ? SLACK : TAUT);
  const from = (c: Cell) => c.wide.map((s) => s.resource).join();
  const drawn = new Map<string, { over: Given; pending: boolean; d: string }>();
  cells.forEach((c, i) => {
    const before = cells[i - 1] ?? c, after = cells[i + 1] ?? c, x = i * 100, at = y(c), a = (y(before) + at) / 2, b = (at + y(after)) / 2, pending = waits(c.wide);
    // What was given for two different places does not run on from one to the other.
    const [l, r] = [before, after].map((o) => (o.over !== "none" && c.over !== "none" && from(o) !== from(c) ? 7 : 0)) as [number, number];
    const d = `M${x + l} ${a}C${x + 12.5} ${(a + at) / 2} ${x + 25} ${at} ${x + 50} ${at}C${x + 75} ${at} ${x + 87.5} ${(at + b) / 2} ${x + 100 - r} ${b}`;
    for (const over of allows(c.over) && denied(c.wide).length ? [c.over, "shut" as const] : [c.over]) {
      const key = `${over} ${pending}`;
      drawn.set(key, { over, pending, d: (drawn.get(key)?.d ?? "") + d });
    }
  });
  // A deny is drawn over what it leaves.
  const paths = [...drawn].sort(([, a], [, b]) => Number(a.over === "shut") - Number(b.over === "shut"));
  return (
    <svg className="run" aria-hidden="true" viewBox={`0 0 ${cells.length * 100} 56`} preserveAspectRatio="none">
      {paths.map(([key, { over, pending, d }]) => <path key={key} data-over={over} data-pending={pending || undefined} d={d} />)}
    </svg>
  );
}

/** Rooms next to each other that are in the same server stand together. */
function groups(rooms: Place[], places: Place[]) {
  const all: { server: Place | null; rooms: Place[] }[] = [];
  for (const room of rooms) {
    const server = places.find((p) => p.id === room.parent && p.kind === "space") ?? null, last = all.at(-1);
    if (last && last.server?.id === server?.id) last.rooms.push(room);
    else all.push({ server, rooms: [room] });
  }
  return all;
}

/** Where somebody is and was let in: the first place with how many more there are, and all of them by name. Of one who is in none of them it says that, and not what they would be let in to. */
export function sum(stands: Stands, member: Somebody, places: Place[]): { short: string; all?: string } {
  const at = spots(stands, member, places), inside = letIn(at), named = (all: typeof at) => all.map(({ place }) => (place.kind === "room" ? told(places, place) : nameOf(place)));
  const is = inside.filter((s) => s.there === "there" && s.own.some((o) => o.in_force)), wide = (s: (typeof at)[number]) => s.place.kind === "space";
  const there = named([...is.filter(wide), ...is.filter((s) => !wide(s))]), [first, ...more] = there;
  const out = places.find((p) => !p.retired && p.kind !== "room" && given(effective(stands, member.id, places, p).own.filter((s) => s.in_force)) === "shut");
  if (out) return { short: t("manage.shutFrom", { place: nameOf(out) }) };
  if (first) return more.length ? { short: t("manage.andMore", { place: first, count: more.length }), all: listed(there) } : { short: first };
  const some = inside.filter((s) => s.own.some((o) => o.in_force)), unsure = some.some((s) => s.there === "unknown");
  if (some.length) return { short: t(unsure ? "manage.unsure" : "manage.notThere"), all: listed(named(some)) };
  // Where some of it is not theirs to read, it is not said that there is nothing.
  return { short: at.some(({ own }) => waits(own)) ? t("manage.notYet") : places.every(readable) ? t("manage.nowhere") : "" };
}
