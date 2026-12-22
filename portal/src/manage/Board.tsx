import { KeyRound, Slash, X } from "lucide-react";
import { Fragment, memo, type CSSProperties, type ReactNode } from "react";
import type { Place, Statement } from "../api/managed";
import type { Managed } from "../api/proposed";
import { Brand } from "../gate/Brand";
import { listed, parts, t, type MessageKey } from "../i18n";
import { Avatar, hue, useNames } from "../shell/people";
import { above, allows, denied, given, looksAfter, type Given, type Stands, type Who } from "./access";

export const GIVEN: Record<Given, MessageKey> = {
  talk: "manage.given.talk", speak: "manage.given.speak", look: "manage.given.look", mute: "manage.only.speak", blind: "manage.only.view", none: "manage.given.none", shut: "manage.given.shut",
};
/** A place by its name, which not every one of them has. */
export const nameOf = (place: Place) => place.name ?? t(place.kind === "room" ? "room.unnamed" : "manage.unnamedPlace");
/** How a place is called where it stands for all that is in it. */
export const called = (place: Place) => (place.kind === "room" ? nameOf(place) : t("manage.allOf", { place: nameOf(place) }));
/** The deny of one thing that stands beside an allow of the other, in words. */
export function partly(own: Statement[]) {
  const [one] = denied(own);
  return !!one && allows(given(own)) && t(one === "speak" ? "manage.only.speak" : "manage.only.view");
}
/** What stands on one place, in words. */
const told = (own: Statement[]) => parts([given(own) !== "none" && t(GIVEN[given(own)]), partly(own)]);
/** What stands on the places around one, nearest first, in words. */
export const around = (stands: Stands, who: Who, places: Place[], place: Place) =>
  above(places, place).flatMap((by) => {
    const own = talking(stands(who, by.id));
    return own.length ? [parts([t("manage.over", { what: told(own), place: nameOf(by) }), waits(own) && t("manage.notYet")])] : [];
  });

const talking = (own: Statement[]) => own.filter((s) => s.action === "speak" || s.action === "view");
const waits = (own: Statement[]) => own.some((s) => !s.in_force);
/** What stands on the room itself, and what all that was given or denied for the places around it comes to. */
type Cell = { own: Statement[]; here: Given; wide: Statement[]; over: Given; says: string };

/** Everyone in a unit against every room of it, with what was given. A knot is given in that room; a line runs through all the rooms of a place it was given for, and is cut where a deny stands on all of it. */
export function Board({ stands, people, unit, rooms, places, open, onOpen, children }: {
  stands: Stands; people: Managed[]; unit: Place; rooms: Place[]; places: Place[]; open: Who | null; onOpen: (who: Who | null) => void; children: (who: Who) => ReactNode;
}) {
  const servers = groups(rooms, places), row = { stands, unit, rooms, places, onOpen };
  return (
    <div className="reachw">
      <table className="reach" style={{ "--n": rooms.length } as CSSProperties}>
        <colgroup><col />{rooms.map((r) => <col key={r.id} className="per" />)}</colgroup>
        <thead>
          {servers.some((g) => g.server) && (
            <tr className="servers">
              <td />
              {servers.map((g) => (g.server ? <th key={g.rooms[0]!.id} scope="colgroup" colSpan={g.rooms.length}><span>{g.server.name}</span></th> : <td key={g.rooms[0]!.id} colSpan={g.rooms.length} />))}
            </tr>
          )}
          <tr>
            <th scope="col"><span className="sr">{t("manage.people")}</span></th>
            {rooms.map((r) => <th key={r.id} scope="col" title={r.name ?? undefined}>{r.platform && <Brand of={r.platform} />}<span>{called(r)}</span></th>)}
          </tr>
        </thead>
        <tbody>
          {[...people, ...(rooms.length ? [null] : [])].map((member) => {
            const who = member?.person.id ?? "anyone";
            return (
              <Fragment key={who}>
                <Row {...row} member={member} open={open === who} />
                {open === who && <tr className="opened"><td colSpan={rooms.length + 1}>{children(who)}</td></tr>}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** Everybody's row but that of the one that changes stays as it is drawn. Without a member it is that of anyone at all. */
const Row = memo(function Row({ member, stands, unit, rooms, places, open, onOpen }: { member: Managed | null; stands: Stands; unit: Place; rooms: Place[]; places: Place[]; open: boolean; onOpen: (who: Who | null) => void }) {
  const names = useNames(), person = member?.person, who = person?.id ?? "anyone";
  const cells = rooms.map((room): Cell => {
    const own = talking(stands(who, room.id)), wide = above(places, room).flatMap((by) => talking(stands(who, by.id)));
    return { own, here: given(own), wide, over: given(wide), says: parts([told(own), waits(own) && t("manage.notYet"), ...around(stands, who, places, room)]) || t("manage.given.none") };
  });
  return (
    <tr className={person ? "soul" : "soul any"} data-open={open || undefined} style={person && ({ "--h": hue(person.id) } as CSSProperties)} onClick={() => onOpen(open ? null : who)}>
      <th scope="row">
        <button type="button" aria-expanded={open}>
          {person ? <Avatar person={person} /> : <span className="av none" aria-hidden="true" />}
          <span>
            <b>{person ? names([person]) : t("manage.anyone")}{person && looksAfter(stands, who, places, unit) && <KeyRound className="i" aria-label={t("manage.keeps", { unit: nameOf(unit) })} />}</b>
            <span className="small soft">{!person ? t("manage.anyoneNote") : member.suspended ? t("manage.suspended") : rooms.length > 0 && sum(stands, who, places)}</span>
          </span>
        </button>
      </th>
      <Knots rooms={rooms} cells={cells} />
    </tr>
  );
});

function Knots({ rooms, cells }: { rooms: Place[]; cells: Cell[] }) {
  return rooms.map((r, i) => {
    const { own, here, wide, over, says } = cells[i]!, cut = denied(wide);
    // What was given here and is denied for all of a place around it stands and has no effect.
    const beneath = own.some((s) => s.effect === "allow" && cut.some((action) => action === s.action));
    return (
      <td key={r.id} data-given={here} data-over={over} data-cut={cut.length || undefined} data-beneath={beneath || undefined} data-partly={(allows(here) && denied(own).length > 0) || undefined} data-pending={waits(own) || undefined} title={`${called(r)}: ${says}`}>
        {i === 0 && <Line cells={cells} />}
        <i aria-hidden="true">{here === "shut" ? <X className="i" /> : (here === "mute" || here === "blind") && <Slash className="i" />}</i>
        <span className="sr">{says}</span>
      </td>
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

/** Where something was given to somebody, by name. */
function sum(stands: Stands, who: Who, places: Place[]): string {
  const where = places.filter((p) => !p.retired).map((p) => ({ p, g: given(stands(who, p.id)) }));
  const out = where.find(({ p, g }) => p.kind !== "room" && g === "shut");
  if (out) return t("manage.shutFrom", { place: nameOf(out.p) });
  return listed(where.filter(({ g }) => allows(g)).map(({ p }) => called(p))) || t("manage.nowhere");
}
