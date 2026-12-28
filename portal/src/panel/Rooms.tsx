import { Link } from "@tanstack/react-router";
import { cn } from "cn";
import { ArrowRight, Hourglass, Plus, SlidersHorizontal, Unplug } from "lucide-react";
import { useState } from "react";
import { Button, buttonVariants } from "@portal/ui/button";
import { isHere, managesRooms, type Place, type RoomSettings } from "../api/managed";
import { Brand } from "../gate/Brand";
import { listed, parts, t } from "../i18n";
import { inTree } from "../manage/access";
import { nameOf } from "../manage/Board";
import { platformName } from "../shell/people";
import { onPhone } from "../shell/phone";
import { Line, Lines } from "./Line";
import { Narrow } from "./Narrow";
import { Choice, Is } from "./parts";
import { addressOfPlace, changes, whyNot } from "./registry";
import { Finds, MANY, named, Over, SortBy, sorted, useSorts, type By } from "./sort";
import { useView } from "./view";
import { p, pn, type Word } from "./words";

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
  const [{ platform }, show] = useView(), [find, setFind] = useState(""), rooms = here.filter((x) => x.kind === "room"), on = [...new Set(rooms.map((x) => x.platform ?? ""))], only = on.find((x) => x === platform);
  const columns: By[] = [{ by: "name", name: p("rooms.name") }, { by: "hears", name: p("rooms.hears") }, { by: "where", name: p("rooms.where") }, { by: "unasked", name: p("rooms.unasked"), down: true }], sorts = useSorts(columns);
  // Put in another order or narrowed, a room stands by itself, and its server beside its name.
  const alone = !!sorts.sort || !!only || !!find.trim(), found = alone ? sorted(rooms.filter((x) => (!only || x.platform === only) && named(find, nameOf(x), lies(x) && nameOf(lies(x)!))), sorts.sort, worth) : here;
  const everywhere = () => { setFind(""); show({ platform: undefined }); }, onWhich = on.length > 1 && <Choice named label={p("rooms.platform")} value={only ?? ALL} onChoose={(to) => show({ platform: to === ALL ? undefined : to })} items={[{ value: ALL, label: p("rooms.anyPlatform") }, ...on.map((x) => ({ value: x, label: platformName(x) }))]} />;
  const phone = onPhone.use(), narrowed = pn("rooms.found", found.length), whose = !can && <p className="small soft">{managesRooms(unit) ? whyNot(unit) : t("manage.addRoomNote")}</p>;
  if (phone) return (
    <>
      {rooms.length > MANY && <Finds label={p("rooms.find")} value={find} onFind={setFind} says={(find.trim() || only) && narrowed}><Narrow chosen={[only, sorts.sort].filter(Boolean).length} onClear={() => show({ platform: undefined, sort: undefined })}>{onWhich}<SortBy of={columns} sorts={sorts} /></Narrow></Finds>}
      {rooms.length > 1 && rooms.length <= MANY && <SortBy of={columns} sorts={sorts} />}
      {!found.length ? <div className="cp-empty"><p>{here.length ? p("rooms.foundNone") : <><b>{p("rooms.none")}</b> {can && p("rooms.noneNext")}</>}</p>{here.length > 0 && <Button variant="outline" onClick={everywhere}>{p("find.clear")}</Button>}</div> : <>
        {/* What is in no server first, and then each server with what is in it. */}
        {found.some((x) => alone || (x.kind === "room" && !lies(x))) && <Lines>{found.filter((x) => alone || (x.kind === "room" && !lies(x))).map((x) => <li key={x.id}><OneRoom room={x} of={alone ? lies(x) : undefined} /></li>)}</Lines>}
        {!alone && found.filter((x) => x.kind === "space").map((server) => <Lines key={server.id}>
          <li className="cp-server"><OneRoom room={server} /></li>
          {found.filter((x) => lies(x) === server).map((x) => <li key={x.id} className="cp-inside"><OneRoom room={x} inside /></li>)}
        </Lines>)}
      </>}
      {whose}
      {(can || changes(top)) && <Lines>
        {can && <li><Line to="/panel/rooms/new" media={<Plus className="i" aria-hidden="true" />} name={p("rooms.add")} /></li>}
        {changes(top) && <li><Line to="/panel/rooms/new-group" media={<Plus className="i" aria-hidden="true" />} name={p("rooms.addGroup")} /></li>}
        {can && unit.kind === "unit" && <li><Line to={addressOfPlace(unit.id)} media={<SlidersHorizontal className="i" aria-hidden="true" />} name={p("rooms.group")} /></li>}
      </Lines>}
      {gone.length > 0 && <Lines title={p("rooms.gone")} note={p("rooms.goneNote")}>{gone.map((x) => <li key={x.id}><Line to={addressOfPlace(x.id)} media={<Brand of={x.platform ?? ""} />} name={nameOf(x)} says={x.kind === "unit" ? p("rooms.kind.unit") : platformName(x.platform ?? "")} /></li>)}</Lines>}
    </>
  );
  return (
    <>
      <div className="cp-lead">
        <h2>{p("rooms.all")}</h2>
        {(can || changes(top)) && <div>{can && unit.kind === "unit" && <Link to={addressOfPlace(unit.id) as never} data-slot="button" className={cn(buttonVariants({ variant: "ghost" }))}>{p("rooms.group")}</Link>}{changes(top) && <AddTo to="new-group" name="rooms.addGroup" plain />}{can && here.length > 0 && <AddTo to="new" name="rooms.add" />}</div>}
      </div>
      {rooms.length > MANY && <Finds label={p("rooms.find")} value={find} onFind={setFind} says={(find.trim() || only) && narrowed}>{onWhich}<SortBy of={columns} sorts={sorts} /></Finds>}
      {rooms.length > 1 && rooms.length <= MANY && <SortBy of={columns} sorts={sorts} />}
      {found.length ? (
        <ul className="rooms">
          <li className="columns">{columns.map((of) => <span key={of.by}><Over of={of} sorts={sorts} /></span>)}</li>
          {found.map((x) => (x.kind === "space" ? <Server key={x.id} server={x} /> : <Room key={x.id} room={x} inside={!alone && !!lies(x)} of={alone ? lies(x) : undefined} />))}
        </ul>
      ) : here.length ? <div className="cp-empty"><p>{p("rooms.foundNone")}</p><Button variant="outline" onClick={everywhere}>{p("find.clear")}</Button></div> : <div className="cp-empty"><p><b>{p("rooms.none")}</b> {can && p("rooms.noneNext")}</p>{can && <AddTo to="new" name="rooms.add" />}</div>}
      {whose}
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

const ALL = "all";
/** What a room is put in order by. One that she takes no part in has nothing in those columns. */
const worth = (x: Place, by: string) => (by === "name" ? nameOf(x) : !x.settings || x.waiting || x.retired ? null : by === "hears" ? hears(x.settings.ambient) : by === "where" ? tellsWhere(x.settings.location_disclosure) : Number(x.settings.home_room && x.settings.proactive));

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

function Room({ room, inside, of }: { room: Place; inside: boolean; /** Its server, where that does not stand above it. */ of?: Place | undefined }) {
  const { settings, waiting, retired } = room;
  return (
    <li className={inside ? "room inside" : "room"} data-retired={retired || undefined}>
      <div className="head">
        <span className="tile"><Brand of={room.platform ?? ""} /></span>
        <span>
          <Link to={addressOfPlace(room.id) as never} className="cp-over">{nameOf(room)}</Link>
          <span className="small soft">{parts([platformName(room.platform ?? ""), of && nameOf(of)])}{settings && !retired && <span className="hears">{t("join.parts")}{t(settings.ambient ? "manage.line.all" : "manage.line.addressed")}</span>}</span>
        </span>
        {waiting || retired ? <span className="cp-is"><StandsThere place={room} /></span> : settings && <Columns settings={settings} />}
        <ArrowRight className="i soft" aria-hidden="true" />
      </div>
      {waiting && <p className="cp-do small">{p("rooms.waitsShort")} <span className="cp-go" aria-hidden="true">{p("rooms.how")}<ArrowRight className="i" /></span></p>}
    </li>
  );
}

/** A room or a server as a row on a phone. What she does there stands below its name, for by themselves the words of the columns say nothing. */
function OneRoom({ room, inside = false, of }: { room: Place; inside?: boolean; of?: Place | undefined }) {
  const { kind, platform, settings, server, waiting, retired, removed, listing } = room, there = !waiting && !retired && !removed;
  const says = parts([of && nameOf(of), ...(!there ? [] : kind === "space" ? [server?.takes_new_channels && p("rooms.set.takes")] : settings ? [p(settings.ambient ? "rooms.does.all" : "rooms.does.addressed"), settings.location_disclosure && p("rooms.does.where"), settings.home_room && settings.proactive && p("rooms.does.unasked")] : []), listing === "unavailable" && t("manage.notListed")]);
  // Inside its server the mark and the word for it would only be said over again.
  return <Line to={addressOfPlace(room.id)} media={!inside && <><Brand of={platform ?? ""} /><span className="sr">{platformName(platform ?? "")}</span></>} name={nameOf(room)} says={says} value={!there && <StandsThere place={room} />} />;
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
