import { ChevronDown } from "lucide-react";
import { useState } from "react";
import type { Place, RoomSettings } from "../api/managed";
import { Brand } from "../gate/Brand";
import { listed, t } from "../i18n";
import { platformName } from "../shell/people";
import { p as say, type Word } from "../panel/words";
import { inTree } from "./access";
import { RoomPeople } from "./RoomPeople";

/** The rooms of a unit and what Nora does in each. */
export function Rooms({ unit, places }: { unit: Place; places: Place[] }) {
  const [open, setOpen] = useState<string | null>(null);
  return (
    <>
      <ul className="rooms">
        <li className="columns" aria-hidden="true"><span>{say("rooms.name")}</span><span>{say("rooms.hears")}</span><span>{say("rooms.where")}</span><span>{say("rooms.unasked")}</span></li>
        {inTree(places, unit.parent).map(({ place }) => place).filter((p) => p.kind === "space" || p.kind === "room").map((p) => (p.kind === "space"
          ? <li key={p.id} className="server"><Brand of={p.platform ?? ""} /><h3>{p.name}</h3><span className="small soft">{t(p.retired ? "manage.retired" : `manage.from.${p.origin}`)}</span>{p.listing === "unavailable" && <span className="small danger">{t("manage.notListed")}</span>}</li>
          : <Room key={p.id} room={p} inside={places.find((s) => s.id === p.parent)?.kind === "space"} unit={unit} places={places} open={open === p.id} onOpen={() => setOpen(open === p.id ? null : p.id)} />))}
      </ul>
      <p className="small soft">{t("manage.addRoomNote")}</p>
    </>
  );
}

function Room({ room, inside, unit, places, open, onOpen }: { room: Place; inside: boolean; unit: Place; places: Place[]; open: boolean; onOpen: () => void }) {
  return (
    <li className={inside ? "room inside" : "room"} data-open={open || undefined} data-retired={room.retired || undefined}>
      <button type="button" className="head" aria-expanded={open} onClick={onOpen}>
        <span className="tile"><Brand of={room.platform ?? ""} /></span>
        <span>
          <b>{room.name ?? t("room.unnamed")}</b>
          <span className="small soft">{room.retired ? t("manage.retired") : <>{platformName(room.platform ?? "")}{room.settings && <span className="hears">{t("join.parts")}{t(room.settings.ambient ? "manage.line.all" : "manage.line.addressed")}</span>}</>}</span>
        </span>
        {/* Where there is room for them, what an opened room says of itself stands beside its name too. */}
        {!room.retired && room.settings && <Columns settings={room.settings} />}
        <ChevronDown className="i turn" aria-hidden="true" />
      </button>
      {open && (
        <div className="facts swap">
          {room.retired && <p className="soft">{t("manage.retiredNote")}</p>}
          {!room.retired && <RoomPeople room={room} unit={unit} places={places} />}
          {room.settings?.purpose && <p>{room.settings.purpose}</p>}
          {room.settings && <Settings settings={room.settings} origin={room.origin} />}
          <p className="small soft">{t("manage.inFile")}</p>
        </div>
      )}
    </li>
  );
}

/** What the head over the column says to the eye is said with each value to whoever hears it. */
const Column = ({ of, children }: { of: Word; children: string }) => <span className="column"><span className="sr">{` ${say(of)}: `}</span>{children}</span>;
const Columns = ({ settings: { ambient, location_disclosure: tells, home_room: home, proactive } }: { settings: RoomSettings }) => (
  <>
    <Column of="rooms.hears">{say(ambient ? "rooms.hears.all" : "rooms.hears.addressed")}</Column>
    <Column of="rooms.where">{say(tells ? "rooms.where.yes" : "rooms.where.no")}</Column>
    <Column of="rooms.unasked">{t(home && proactive ? "manage.yes" : "manage.no")}</Column>
  </>
);

function Settings({ settings, origin }: { settings: RoomSettings; origin: Place["origin"] }) {
  return (
    <dl>
      <div><dt>{t("manage.fact.hears")}</dt><dd>{t(settings.ambient ? "manage.hears.all" : "manage.hears.addressed")}</dd></div>
      <div><dt>{t("manage.fact.where")}</dt><dd>{t(settings.location_disclosure ? "manage.tellsWhere" : "manage.tellsWhereNot")}</dd></div>
      <div><dt>{t("manage.fact.unasked")}</dt><dd>{t(settings.home_room && settings.proactive ? "manage.unasked" : "manage.unaskedNot")}</dd></div>
      {settings.voice && <div><dt>{t("manage.fact.voice")}</dt><dd>{t("manage.voice")}</dd></div>}
      <div><dt>{t("manage.fact.tools")}</dt><dd>{settings.tools.length ? listed(settings.tools) : t("manage.noTools")}</dd></div>
      <div><dt>{t("manage.fact.from")}</dt><dd>{t(`manage.from.${origin}`)}</dd></div>
    </dl>
  );
}
