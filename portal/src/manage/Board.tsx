import { KeyRound, X } from "lucide-react";
import { Fragment, type CSSProperties, type ReactNode } from "react";
import type { Access, Member, Place } from "../api/proposed";
import { Brand } from "../gate/Brand";
import { t, tn, type MessageKey } from "../i18n";
import { Avatar, hue, useNames } from "../shell/people";
import { levelOf, looksAfter, type Level } from "./access";

export const LEVEL: Record<Level, MessageKey> = { talk: "manage.level.talk", speak: "manage.level.speak", look: "manage.level.look", none: "manage.level.none", shut: "manage.level.shut" };
const IN = new Set<Level>(["talk", "speak", "look"]);

/** Everyone in a unit against every room of it. One line runs through each row: whole where they are in, slack where they are not, cut where they are shut out. */
export function Board({ access, members, unit, rooms, places, open, onOpen, children }: {
  access: Access; members: Member[]; unit: Place; rooms: Place[]; places: Place[]; open: string | null; onOpen: (id: string | null) => void; children: (member: Member) => ReactNode;
}) {
  const names = useNames();
  const servers = groups(rooms, places);
  const anyone = rooms.map((r) => levelOf(access.anyone, r.id));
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
            {rooms.map((r) => <th key={r.id} scope="col" title={r.name ?? undefined}>{r.platform && <Brand of={r.platform} />}<span>{r.name ?? t("room.unnamed")}</span></th>)}
          </tr>
        </thead>
        <tbody>
          {members.map((m) => {
            const levels = rooms.map((r): Level => (m.suspended ? "none" : levelOf(m.verdicts, r.id))), isOpen = open === m.person.id;
            return (
              <Fragment key={m.person.id}>
                <tr className="soul" data-open={isOpen || undefined} style={{ "--h": hue(m.person.id) } as CSSProperties} onClick={() => onOpen(isOpen ? null : m.person.id)}>
                  <th scope="row">
                    <button type="button" aria-expanded={isOpen}>
                      <Avatar person={m.person} />
                      <span>
                        <b>{names([m.person])}{looksAfter(m, unit.id).length > 0 && <KeyRound className="i" aria-label={t("manage.looksAfter", { unit: unit.name ?? "" })} />}</b>
                        <span className="small soft">{sum(m, unit, levels)}</span>
                      </span>
                    </button>
                  </th>
                  <Knots rooms={rooms} levels={levels} />
                </tr>
                {isOpen && <tr className="opened"><td colSpan={rooms.length + 1}>{children(m)}</td></tr>}
              </Fragment>
            );
          })}
          {anyone.some((l) => IN.has(l)) && (
            <tr className="soul any">
              <th scope="row"><div><span className="av none" aria-hidden="true" /><span><b>{t("manage.anyone")}</b><span className="small soft">{t("manage.anyoneNote")}</span></span></div></th>
              <Knots rooms={rooms} levels={anyone} />
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}

function Knots({ rooms, levels }: { rooms: Place[]; levels: Level[] }) {
  return rooms.map((r, i) => (
    <td key={r.id} data-level={levels[i]} title={`${r.name ?? t("room.unnamed")}: ${t(LEVEL[levels[i]!])}`}>
      {i === 0 && <Line levels={levels} />}
      <i aria-hidden="true">{levels[i] === "shut" && <X className="i" />}</i>
      <span className="sr">{t(LEVEL[levels[i]!])}</span>
    </td>
  ));
}

/** Height the line hangs at, and how far from a knot it is cut, in a box 100 wide for each room. */
const TAUT = 28, SLACK = 40, CUT = 20;

function Line({ levels }: { levels: Level[] }) {
  const y = (l: Level) => (l === "none" ? SLACK : TAUT);
  return (
    <svg className="run" aria-hidden="true" viewBox={`0 0 ${levels.length * 100} 56`} preserveAspectRatio="none" style={{ "--n": levels.length } as CSSProperties}>
      {levels.map((l, i) => {
        const before = i ? levels[i - 1]! : l === "none" ? "none" : "talk";
        const from = i ? i * 100 - 50 + (before === "shut" ? CUT : 0) : 0, to = i * 100 + 50 - (l === "shut" ? CUT : 0), bend = (to - from) / 2;
        return <path key={i} className={IN.has(before) && IN.has(l) ? "on" : undefined} style={{ "--i": i } as CSSProperties} pathLength={1} d={`M${from} ${y(before)}C${from + bend} ${y(before)} ${to - bend} ${y(l)} ${to} ${y(l)}`} />;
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

function sum(m: Member, unit: Place, levels: Level[]): string {
  if (m.suspended) return t("manage.suspended");
  if (levelOf(m.verdicts, unit.id) === "shut") return t("manage.level.shut");
  const inside = levels.filter((l) => IN.has(l)).length;
  return inside === 0 ? t("manage.nowhere") : inside === levels.length ? t("manage.everywhere") : tn("manage.inRooms", inside, { all: levels.length });
}
