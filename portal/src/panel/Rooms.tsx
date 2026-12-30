import { cn } from "cn";
import { ArrowRight, ChevronRight, Hourglass, Plus, SlidersHorizontal, Unplug } from "lucide-react";
import { useState } from "react";
import { buttonVariants } from "@portal/ui/button";
import { isHere, managesRooms, type Place, type RoomSettings } from "../api/managed";
import { Brand } from "../gate/Brand";
import { listed, parts, t } from "../i18n";
import { inTree } from "../manage/access";
import { nameOf } from "../manage/Board";
import { platformName } from "../shell/people";
import { onPhone } from "../shell/phone";
import { DataTable, type Column } from "./DataTable";
import { Line, Lines } from "./Line";
import { PanelLink, panelLink } from "./link";
import { Choice, Is } from "./parts";
import { addressOfPlace, changes, whyNot } from "./registry";
import { MANY, named } from "./sort";
import { useOnward, useView } from "./view";
import { p, pn, type Word } from "./words";

/** Whether it is there, and what is missing where it is not. */
export function StandsThere({ place }: { place: Place }) {
  return place.waiting ? <Is mood="soft" mark={Hourglass}>{p("rooms.is.waiting")}</Is> : place.removed ? <Is mood="soft" mark={Unplug}>{p("rooms.is.removed")}</Is> : place.retired ? <Is mood="soft" mark={Unplug}>{p("rooms.is.gone")}</Is> : <Is mood="ok">{p("rooms.is.here")}</Is>;
}
const AddTo = ({ to, name, plain = false }: { to: "new" | "new-group"; name: Word; plain?: boolean }) => <PanelLink to={panelLink("rooms", to)} {...useOnward()} data-slot="button" className={cn(buttonVariants({ variant: plain ? "ghost" : "outline" }))}><Plus aria-hidden="true" />{p(name)}</PanelLink>;

/** Whether what she does there holds: not in one that waits for a sign or is no longer there. */
const does = ({ waiting, retired, settings }: Place) => (!waiting && !retired ? settings : null);

/** The rooms of a group and what Nora does in each. Each leads to where it is changed. `every` is all that the one who looks looks after. */
export function Rooms({ unit, places, every }: { unit: Place; places: Place[]; every: Place[] }) {
  const all = inTree(places, unit.parent).map(({ place }) => place).filter((x) => x.kind === "space" || x.kind === "room"), can = changes(unit), top = every.find((x) => x.kind === "instance");
  // What goes with its server is told with the server.
  const lies = (x: Place) => every.find((s) => s.id === x.parent && s.kind === "space"), here = all.filter((x) => !x.removed && !lies(x)?.removed), gone = [...all.filter((x) => x.removed && !lies(x)?.removed), ...every.filter((x) => x.kind === "unit" && x.removed)];
  const [{ platform, sort }, show] = useView(), [find, setFind] = useState(""), rooms = here.filter((x) => x.kind === "room"), phone = onPhone.use();
  const servers = here.filter((x) => x.kind === "space"), within = (server: Place) => rooms.filter((x) => lies(x)?.id === server.id), full = servers.filter((s) => within(s).length);
  // A server heads what is in it and is no row, so that a phone counts the same as a wide page does. One without rooms is a row as a room is.
  const items = here.filter((x) => !full.includes(x)), headOf = (x: Place) => full.find((s) => s.id === lies(x)?.id), on = [...new Set(items.map((x) => x.platform ?? ""))], only = on.find((x) => x === platform);
  const onward = useOnward();
  const columns: Column<Place>[] = [
    { id: "name", name: p("rooms.name"), names: true, cell: nameOf, by: nameOf },
    { id: "stands", name: p("rooms.stands"), cell: (x) => <HowItStands place={x} />, by: standsAs },
    { id: "hears", name: p("rooms.hears"), cell: (x) => does(x) && hears(does(x)!.ambient), by: (x) => does(x) && hears(does(x)!.ambient) },
    { id: "where", name: p("rooms.where"), cell: (x) => does(x) && tellsWhere(does(x)!.location_disclosure), by: (x) => does(x) && tellsWhere(does(x)!.location_disclosure) },
    { id: "unasked", name: p("rooms.unasked"), cell: (x) => does(x) && t(writes(does(x)!) ? "manage.yes" : "manage.no"), by: (x) => does(x) && Number(writes(does(x)!)), down: true },
  ];
  // Narrowed, what is left stands as it did. Put in another order, a room stands by itself, and its server beside its name.
  const narrowed = !!only || !!find.trim(), ordered = columns.some((c) => c.id === sort?.replace(/^-/, ""));
  // What is in no server first, and then each server's.
  const rows = [...items.filter((x) => !headOf(x)), ...full.flatMap(within)].filter((x) => (!only || x.platform === only) && named(find, nameOf(x), lies(x) && nameOf(lies(x)!)));
  const group = (x: Place) => { const server = headOf(x); return server ? { id: server.id, name: <ServerHead server={server} phone={phone} /> } : null; };
  const everywhere = () => { setFind(""); show({ platform: undefined }); }, onWhich = on.length > 1 && <Choice named label={p("rooms.platform")} value={only ?? ALL} onChoose={(to) => show({ platform: to === ALL ? undefined : to })} items={[{ value: ALL, label: p("rooms.anyPlatform") }, ...on.map((x) => ({ value: x, label: platformName(x) }))]} />;
  /** What is left of them: the rooms, and each server that is a row for having none. */
  const found = (left: Place[]) => { const bare = left.filter((x) => x.kind === "space").length; return parts([(left.length > bare || !bare) && pn("rooms.found", left.length - bare), bare > 0 && pn("rooms.foundServers", bare)]); };
  const none = <div className="cp-empty"><p><b>{p("rooms.none")}</b> {can && p("rooms.noneNext")}</p>{!phone && can && <AddTo to="new" name="rooms.add" />}</div>;
  const table = (
    <div className="cp-rooms">
      <DataTable label={p("rooms.all")} columns={columns} rows={rows} id={(x) => x.id} to={(x) => addressOfPlace(x.id)} group={group} empty={none}
        mark={(x) => <Mark place={x} inside={!ordered && !!headOf(x)} phone={phone} />}
        says={(x) => parts([platformName(x.platform ?? ""), ordered && lies(x) && nameOf(lies(x)!)])} short={(x) => inShort(x, ordered ? lies(x) : undefined)}
        {...(rooms.length > MANY && { find: { label: p("rooms.find"), value: find, onFind: setFind } })}
        {...((rooms.length > MANY || only) && onWhich && { filters: { controls: onWhich, chosen: Number(!!only), onClear: everywhere } })}
        {...(narrowed && { count: found(rows) })} />
    </div>
  );
  const whose = !can && <p className="small soft">{managesRooms(unit) ? whyNot(unit) : t("manage.addRoomNote")}</p>;
  if (phone) return (
    <>
      {table}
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
        {(can || changes(top)) && <div>{can && unit.kind === "unit" && <PanelLink to={addressOfPlace(unit.id)} {...onward} data-slot="button" className={cn(buttonVariants({ variant: "ghost" }))}>{p("rooms.group")}</PanelLink>}{changes(top) && <AddTo to="new-group" name="rooms.addGroup" plain />}{can && here.length > 0 && <AddTo to="new" name="rooms.add" />}</div>}
      </div>
      {table}
      {whose}
      {gone.length > 0 && (
        <section className="blk">
          <h2>{p("rooms.gone")}</h2>
          <p className="small soft">{p("rooms.goneNote")}</p>
          <ul className="cp-rest">{gone.map((x) => (
            <li key={x.id}>
              <span className="tile"><Brand of={x.platform ?? ""} /></span>
              <span><PanelLink to={addressOfPlace(x.id)} {...onward} className="cp-over">{nameOf(x)}</PanelLink><span className="small soft">{x.kind === "unit" ? p("rooms.kind.unit") : platformName(x.platform ?? "")}</span></span>
              <ArrowRight className="i soft" aria-hidden="true" />
            </li>
          ))}</ul>
        </section>
      )}
    </>
  );
}

const ALL = "all";
const writes = ({ home_room: home, proactive }: RoomSettings) => !!(home && proactive);
/** What a room is put in order by where the column says how it stands: its word there. */
const standsAs = ({ waiting, removed, retired }: Place) => p(waiting ? "rooms.is.waiting" : removed ? "rooms.is.removed" : retired ? "rooms.is.gone" : "rooms.is.here");

/** How a room or a server stands, and of one that waits what that means and what there is to do about it at its page. */
function HowItStands({ place }: { place: Place }) {
  return (
    <>
      <StandsThere place={place} />
      {place.server?.takes_new_channels && <span className="cp-do small soft">{p("rooms.set.takes")}</span>}
      {place.listing === "unavailable" && <span className="cp-do small danger">{t("manage.notListed")}</span>}
      {place.waiting && <span className="cp-do small">{p("rooms.waitsShort")} <span className="cp-go" aria-hidden="true">{p("rooms.how")}<ArrowRight className="i" /></span></span>}
    </>
  );
}

/** What stands above the rooms of one server: its name, which leads to its page, and what is not as usual with it. */
function ServerHead({ server, phone }: { server: Place; phone: boolean }) {
  return (
    <span className="cp-server-head">
      <Brand of={server.platform ?? ""} /><PanelLink to={addressOfPlace(server.id)} {...useOnward()}>{nameOf(server)}{phone && <ChevronRight className="i soft" aria-hidden="true" />}</PanelLink>
      {isHere(server) && !server.retired ? server.server?.takes_new_channels && <span className="small soft">{p("rooms.set.takes")}</span> : <StandsThere place={server} />}
      {server.listing === "unavailable" && <span className="small danger">{t("manage.notListed")}</span>}
      {server.waiting && <span className="small cp-waits">{p("rooms.waitsShort")}</span>}
    </span>
  );
}

/** Its platform's own mark. Inside its server, on a phone, the mark and the word for it would only be said over again. */
function Mark({ place: { kind, platform }, inside, phone }: { place: Place; inside: boolean; phone: boolean }) {
  if (phone && inside) return null;
  return <span className={kind === "space" ? "cp-server-mark" : inside ? "cp-inside-mark" : undefined}><Brand of={platform ?? ""} />{phone && <span className="sr">{platformName(platform ?? "")}</span>}</span>;
}

/** A room or a server as a row on a phone. What she does there stands below its name, for by themselves the words of the columns say nothing. */
function inShort(room: Place, of: Place | undefined) {
  const { kind, settings, server, waiting, retired, removed, listing } = room, there = !waiting && !retired && !removed;
  const says = parts([of && nameOf(of), ...(!there ? [] : kind === "space" ? [server?.takes_new_channels && p("rooms.set.takes")] : settings ? [p(settings.ambient ? "rooms.does.all" : "rooms.does.addressed"), settings.location_disclosure && p("rooms.does.where"), writes(settings) && p("rooms.does.unasked")] : []), listing === "unavailable" && t("manage.notListed")]);
  return { says, value: !there && <StandsThere place={room} /> };
}

export const hears = (all: boolean) => p(all ? "rooms.hears.all" : "rooms.hears.addressed");
export const tellsWhere = (yes: boolean) => p(yes ? "rooms.where.yes" : "rooms.where.no");
/** Tool servers by what they are called, as far as that is told. */
export const toolNames = (ids: string[], known: { id: string; name: string }[] | null | undefined) => (ids.length ? listed(ids.map((id) => known?.find((s) => s.id === id)?.name ?? id)) : p("rooms.set.noTools"));
