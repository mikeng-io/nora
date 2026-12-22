import { ChevronDown } from "lucide-react";
import { useState } from "react";
import type { Place, RoomSettings } from "../api/proposed";
import { Brand } from "../gate/Brand";
import { listed, parts, t } from "../i18n";
import { platformName } from "../shell/people";
import { inTree } from "./access";
import { ToSay } from "./parts";

/** The rooms of a unit and what Nora does in each. */
export function Rooms({ unit, places }: { unit: Place; places: Place[] }) {
  const [open, setOpen] = useState<string | null>(null);
  return (
    <>
      <ul className="rooms">
        {inTree(places, unit.parent).map(({ place }) => place).filter((p) => p.kind === "space" || p.kind === "room").map((p) => (p.kind === "space"
          ? <li key={p.id} className="server"><Brand of={p.platform ?? ""} /><h3>{p.name}</h3><span className="small soft">{t("manage.server")}</span></li>
          : <Room key={p.id} room={p} inside={places.find((s) => s.id === p.parent)?.kind === "space"} open={open === p.id} onOpen={() => setOpen(open === p.id ? null : p.id)} />))}
      </ul>
      <ToSay title={t("manage.addRoom")} note={t("manage.addRoomNote")} words={t("manage.registerWords", { unit: unit.name ?? "" })} />
    </>
  );
}

function Room({ room, inside, open, onOpen }: { room: Place; inside: boolean; open: boolean; onOpen: () => void }) {
  return (
    <li className={inside ? "room inside" : "room"} data-open={open || undefined} data-retired={room.retired || undefined}>
      <button type="button" className="head" aria-expanded={open} onClick={onOpen}>
        <span className="tile"><Brand of={room.platform ?? ""} /></span>
        <span>
          <b>{room.name ?? t("room.unnamed")}</b>
          <span className="small soft">{room.retired ? t("manage.retired") : parts([platformName(room.platform ?? ""), room.settings && t(`manage.hears.${room.settings.hears}`)])}</span>
        </span>
        <ChevronDown className="i turn" aria-hidden="true" />
      </button>
      {open && (
        <div className="facts swap">
          {room.retired && <p className="soft">{t("manage.retiredNote")}</p>}
          {room.settings && <Settings settings={room.settings} origin={room.origin} />}
          <p className="small soft">{t("manage.inFile")}</p>
        </div>
      )}
    </li>
  );
}

function Settings({ settings, origin }: { settings: RoomSettings; origin: Place["origin"] }) {
  return (
    <dl>
      <div><dt>{t("manage.fact.hears")}</dt><dd>{t(`manage.hears.${settings.hears}`)}</dd></div>
      <div><dt>{t("manage.fact.where")}</dt><dd>{t(settings.tells_where ? "manage.tellsWhere" : "manage.tellsWhereNot")}</dd></div>
      <div><dt>{t("manage.fact.tools")}</dt><dd>{settings.tools.length ? listed(settings.tools) : t("manage.noTools")}</dd></div>
      <div><dt>{t("manage.fact.from")}</dt><dd>{t(`manage.from.${origin}`)}</dd></div>
    </dl>
  );
}
