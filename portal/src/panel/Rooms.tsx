import { Link } from "@tanstack/react-router";
import { cn } from "cn";
import { ArrowRight, Hourglass, Plus, Unplug } from "lucide-react";
import { buttonVariants } from "@portal/ui/button";
import { isHere, managesRooms, type Place, type RoomSettings } from "../api/managed";
import { Brand } from "../gate/Brand";
import { listed, t } from "../i18n";
import { inTree } from "../manage/access";
import { nameOf } from "../manage/Board";
import { platformName } from "../shell/people";
import { Is } from "./parts";
import { addressOfPlace, changes, whyNot } from "./registry";
import { p, type Word } from "./words";

/** Whether it is there, and what is missing where it is not. */
export function StandsThere({ place }: { place: Place }) {
  return place.waiting ? <Is mood="soft" mark={Hourglass}>{p("rooms.is.waiting")}</Is> : place.removed ? <Is mood="soft" mark={Unplug}>{p("rooms.is.removed")}</Is> : place.retired ? <Is mood="soft" mark={Unplug}>{p("rooms.is.gone")}</Is> : <Is mood="ok">{p("rooms.is.here")}</Is>;
}
const AddTo = ({ to, name, plain = false }: { to: "new" | "new-group"; name: Word; plain?: boolean }) => <Link to={`/panel/rooms/${to}` as never} data-slot="button" className={cn(buttonVariants({ variant: plain ? "ghost" : "outline" }))}><Plus aria-hidden="true" />{p(name)}</Link>;

/** The rooms of a group and what Nora does in each. Each leads to where it is changed. `every` is all that the one who looks looks after. */
export function Rooms({ unit, places, every }: { unit: Place; places: Place[]; every: Place[] }) {
  const all = inTree(places, unit.parent).map(({ place }) => place).filter((x) => x.kind === "space" || x.kind === "room"), can = changes(unit), top = every.find((x) => x.kind === "instance");
  // What goes with its server is told with the server.
  const lies = (x: Place) => every.find((s) => s.id === x.parent && s.kind === "space"), here = all.filter((x) => !x.removed && !lies(x)?.removed), gone = [...all.filter((x) => x.removed && !lies(x)?.removed), ...every.filter((x) => x.kind === "unit" && x.removed)];
  return (
    <>
      <div className="cp-lead">
        <h2>{p("rooms.all")}</h2>
        {(can || changes(top)) && <div>{can && unit.kind === "unit" && <Link to={addressOfPlace(unit.id) as never} data-slot="button" className={cn(buttonVariants({ variant: "ghost" }))}>{p("rooms.group")}</Link>}{changes(top) && <AddTo to="new-group" name="rooms.addGroup" plain />}{can && here.length > 0 && <AddTo to="new" name="rooms.add" />}</div>}
      </div>
      {here.length ? (
        <ul className="rooms">
          <li className="columns" aria-hidden="true"><span>{p("rooms.name")}</span><span>{p("rooms.hears")}</span><span>{p("rooms.where")}</span><span>{p("rooms.unasked")}</span></li>
          {here.map((x) => (x.kind === "space" ? <Server key={x.id} server={x} /> : <Room key={x.id} room={x} inside={!!lies(x)} />))}
        </ul>
      ) : <div className="cp-empty"><p><b>{p("rooms.none")}</b> {can && p("rooms.noneNext")}</p>{can && <AddTo to="new" name="rooms.add" />}</div>}
      {!can && <p className="small soft">{managesRooms(unit) ? whyNot(unit) : t("manage.addRoomNote")}</p>}
      {gone.length > 0 && (
        <section className="blk">
          <h2>{p("rooms.gone")}</h2>
          <p className="small soft">{p("rooms.goneNote")}</p>
          <ul className="cp-rest">{gone.map((x) => (
            <li key={x.id}>
              <span className="tile"><Brand of={x.platform ?? ""} /></span>
              <span><Link to={addressOfPlace(x.id) as never} className="cp-over">{nameOf(x)}</Link><span className="small soft">{x.kind === "unit" ? p("rooms.kind.unit") : platformName(x.platform ?? "")}</span></span>
              <span className="cp-go" aria-hidden="true">{p("con.look")}<ArrowRight className="i" /></span>
            </li>
          ))}</ul>
        </section>
      )}
    </>
  );
}

function Server({ server }: { server: Place }) {
  return (
    <li className="server">
      <Brand of={server.platform ?? ""} /><h3><Link to={addressOfPlace(server.id) as never} className="cp-over">{nameOf(server)}</Link></h3>
      {isHere(server) && !server.retired ? server.server?.takes_new_channels && <span className="small soft">{p("rooms.set.takes")}</span> : <StandsThere place={server} />}
      {server.listing === "unavailable" && <span className="small danger">{t("manage.notListed")}</span>}
      <ArrowRight className="i soft" aria-hidden="true" />
      {server.waiting && <p className="small">{p("rooms.waitsShort")}</p>}
    </li>
  );
}

function Room({ room, inside }: { room: Place; inside: boolean }) {
  const { settings, waiting, retired } = room;
  return (
    <li className={inside ? "room inside" : "room"} data-retired={retired || undefined}>
      <div className="head">
        <span className="tile"><Brand of={room.platform ?? ""} /></span>
        <span>
          <Link to={addressOfPlace(room.id) as never} className="cp-over">{nameOf(room)}</Link>
          <span className="small soft">{platformName(room.platform ?? "")}{settings && !retired && <span className="hears">{t("join.parts")}{t(settings.ambient ? "manage.line.all" : "manage.line.addressed")}</span>}</span>
        </span>
        {waiting || retired ? <span className="cp-is"><StandsThere place={room} /></span> : settings && <Columns settings={settings} />}
        <ArrowRight className="i soft" aria-hidden="true" />
      </div>
      {waiting && <p className="cp-do small">{p("rooms.waitsShort")} <span className="cp-go" aria-hidden="true">{p("rooms.how")}<ArrowRight className="i" /></span></p>}
    </li>
  );
}

/** What the head over the column says to the eye is said with each value to whoever hears it. */
const Column = ({ of, children }: { of: Word; children: string }) => <span className="column"><span className="sr">{` ${p(of)}: `}</span>{children}</span>;
const Columns = ({ settings: { ambient, location_disclosure: tells, home_room: home, proactive } }: { settings: RoomSettings }) => (
  <>
    <Column of="rooms.hears">{hears(ambient)}</Column>
    <Column of="rooms.where">{tellsWhere(tells)}</Column>
    <Column of="rooms.unasked">{t(home && proactive ? "manage.yes" : "manage.no")}</Column>
  </>
);
export const hears = (all: boolean) => p(all ? "rooms.hears.all" : "rooms.hears.addressed");
export const tellsWhere = (yes: boolean) => p(yes ? "rooms.where.yes" : "rooms.where.no");
/** Tool servers by what they are called, as far as that is told. */
export const toolNames = (ids: string[], known: { id: string; name: string }[] | null | undefined) => (ids.length ? listed(ids.map((id) => known?.find((s) => s.id === id)?.name ?? id)) : p("rooms.set.noTools"));
