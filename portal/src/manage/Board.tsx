import { KeyRound, X } from "lucide-react";
import { Fragment, type CSSProperties, type ReactNode } from "react";
import type { Managed, Place, Statement } from "../api/proposed";
import { Brand } from "../gate/Brand";
import { listed, parts, t, type MessageKey } from "../i18n";
import { Avatar, hue, useNames } from "../shell/people";
import { above, given, looksAfter, on, type Given, type Who } from "./access";

export const GIVEN: Record<Given, MessageKey> = { talk: "manage.given.talk", speak: "manage.given.speak", look: "manage.given.look", none: "manage.given.none", shut: "manage.given.shut" };
/** How a place is called where it stands for all that is in it. */
export const called = (place: Place) => (place.kind === "room" ? place.name ?? t("room.unnamed") : t("manage.allOf", { place: place.name ?? "" }));
/** What was given in the room itself, what was given for all of each place it is in, which of those is drawn, and whether some of it is not in force yet. */
type Cell = { here: Given; wide: { by: Place; over: Given }[]; over: Given; by: Place | null; pending: boolean };

/** Everyone in a unit against every room of it, with what was given. A knot is given in that room; a line runs through all the rooms of a place it was given for, and is cut where somebody is shut out of all of it. */
export function Board({ statements, people, unit, rooms, places, open, onOpen, children }: {
  statements: Statement[]; people: Managed[]; unit: Place; rooms: Place[]; places: Place[]; open: Who | null; onOpen: (who: Who | null) => void; children: (who: Who) => ReactNode;
}) {
  const names = useNames();
  const servers = groups(rooms, places);
  const cells = (who: Who) => rooms.map((room): Cell => {
    const own = on(statements, who, room.id), wide = above(places, room).map((by) => ({ by, over: given(on(statements, who, by.id)) })).filter((w) => w.over !== "none");
    // A deny from anywhere above is drawn before all else, and else the widest, so its line runs on.
    const most = wide.find((w) => w.over === "shut") ?? wide.at(-1);
    return { here: given(own), wide, over: most?.over ?? "none", by: most?.by ?? null, pending: own.some((s) => !s.in_force) };
  });
  const row = (who: Who, face: ReactNode, name: ReactNode, line: string, style?: CSSProperties) => (
    <Fragment key={who}>
      <tr className={who === "anyone" ? "soul any" : "soul"} data-open={open === who || undefined} style={style} onClick={() => onOpen(open === who ? null : who)}>
        <th scope="row"><button type="button" aria-expanded={open === who}>{face}<span><b>{name}</b><span className="small soft">{line}</span></span></button></th>
        <Knots rooms={rooms} cells={cells(who)} />
      </tr>
      {open === who && <tr className="opened"><td colSpan={rooms.length + 1}>{children(who)}</td></tr>}
    </Fragment>
  );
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
          {people.map(({ person, suspended }) => row(
            person.id, <Avatar person={person} />,
            <>{names([person])}{looksAfter(statements, person.id, unit.id) && <KeyRound className="i" aria-label={t("manage.keeps", { unit: unit.name ?? "" })} />}</>,
            suspended ? t("manage.suspended") : sum(statements, person.id, places), { "--h": hue(person.id) } as CSSProperties,
          ))}
          {row("anyone", <span className="av none" aria-hidden="true" />, t("manage.anyone"), t("manage.anyoneNote"))}
        </tbody>
      </table>
    </div>
  );
}

const says = ({ here, wide, pending }: Cell) =>
  parts([here !== "none" && t(GIVEN[here]), ...wide.map(({ by, over }) => t("manage.over", { what: t(GIVEN[over]), place: by.name ?? "" })), pending && t("manage.notYet")]) || t("manage.given.none");

function Knots({ rooms, cells }: { rooms: Place[]; cells: Cell[] }) {
  return rooms.map((r, i) => {
    const cell = cells[i]!;
    return (
      <td key={r.id} data-given={cell.here} data-over={cell.over} data-pending={cell.pending || undefined} title={`${called(r)}: ${says(cell)}`}>
        {i === 0 && <Line cells={cells} />}
        <i aria-hidden="true">{cell.here === "shut" && <X className="i" />}</i>
        <span className="sr">{says(cell)}</span>
      </td>
    );
  });
}

/** Height the line hangs at, in a box 100 wide for each room. */
const TAUT = 28, SLACK = 40;
const allows = (g: Given) => g !== "none" && g !== "shut";

function Line({ cells }: { cells: Cell[] }) {
  const y = (c: Cell) => (c.here === "none" && !allows(c.over) ? SLACK : TAUT);
  return (
    <svg className="run" aria-hidden="true" viewBox={`0 0 ${cells.length * 100} 56`} preserveAspectRatio="none" style={{ "--n": cells.length } as CSSProperties}>
      {cells.map((c, i) => {
        const before = cells[i - 1] ?? c, from = i ? i * 100 - 50 : 0, to = i * 100 + 50, bend = (to - from) / 2;
        // Only what was given for one and the same place runs on from room to room.
        const one = before.by?.id === c.by?.id ? c.over : "none";
        return <path key={i} data-over={one} style={{ "--i": i } as CSSProperties} d={`M${from} ${y(before)}C${from + bend} ${y(before)} ${to - bend} ${y(c)} ${to} ${y(c)}`} />;
      })}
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
function sum(statements: Statement[], who: Who, places: Place[]): string {
  const where = places.filter((p) => !p.retired).map((p) => ({ p, g: given(on(statements, who, p.id)) }));
  const out = where.find(({ p, g }) => p.kind !== "room" && g === "shut");
  if (out) return t("manage.shutFrom", { place: out.p.name ?? "" });
  return listed(where.filter(({ g }) => allows(g)).map(({ p }) => called(p))) || t("manage.nowhere");
}
