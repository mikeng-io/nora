import { Check, ChevronDown, Copy, FileLock2 } from "lucide-react";
import { useState } from "react";
import type { Access, Place, RoomFacts } from "../api/proposed";
import { Brand } from "../gate/Brand";
import { listed, parts, t, tn } from "../i18n";
import { Avatars, platformName, useNames } from "../shell/people";
import { clock } from "../time";
import { inTree, may, talkers } from "./access";
import { Sure, useManage } from "./parts";

/** The rooms of a unit, each with who may talk there and what Nora does in it. */
export function Rooms({ access, unit, places }: { access: Access; unit: Place; places: Place[] }) {
  const [open, setOpen] = useState<string | null>(null);
  const all = inTree(places).map(({ place }) => place);
  return (
    <>
      <ul className="rooms">
        {all.filter((p) => p.kind !== "unit").map((p) => (p.kind === "space"
          ? <li key={p.id} className="server"><Brand of={p.platform ?? ""} /><h3>{p.name}</h3><span className="small soft">{t("manage.server")}</span></li>
          : <Room key={p.id} room={p} access={access} inside={places.find((s) => s.id === p.parent)?.kind === "space"} open={open === p.id} onOpen={() => setOpen(open === p.id ? null : p.id)} />))}
      </ul>
      <Another unit={unit} />
    </>
  );
}

function Room({ room, access, inside, open, onOpen }: { room: Place; access: Access; inside: boolean; open: boolean; onOpen: () => void }) {
  const { people, anyone } = talkers(access, room.id), facts = room.room;
  return (
    <li className={inside ? "room inside" : "room"} data-open={open || undefined}>
      <button type="button" className="head" aria-expanded={open} onClick={onOpen}>
        <span className="tile"><Brand of={room.platform ?? ""} /></span>
        <span>
          <b>{room.name ?? t("room.unnamed")}</b>
          <span className="small soft">{parts([anyone ? t("manage.anyoneTalks") : tn("manage.talkHere", people.length), facts && (facts.members === null ? t("manage.membersUnknown") : tn("manage.members", facts.members))])}</span>
        </span>
        <Avatars people={people.slice(0, 5).map((m) => m.person)} />
        <ChevronDown className="i turn" aria-hidden="true" />
      </button>
      {open && facts && <Facts room={room} facts={facts} />}
    </li>
  );
}

function Facts({ room, facts }: { room: Place; facts: RoomFacts }) {
  const { manage, busy, failure } = useManage();
  const names = useNames();
  const [name, setName] = useState<string | null>(null);
  const [removing, setRemoving] = useState(false);
  const can = may(room, "manage_grants");
  return (
    <div className="facts swap">
      <dl>
        <div><dt>{t("manage.fact.hears")}</dt><dd>{t(`manage.hears.${facts.hears}`)}</dd></div>
        <div><dt>{t("manage.fact.where")}</dt><dd>{t(facts.tells_where ? "manage.tellsWhere" : "manage.tellsWhereNot")}</dd></div>
        <div><dt>{t("manage.fact.tools")}</dt><dd>{facts.tools.length ? listed(facts.tools) : t("manage.noTools")}</dd></div>
        <div><dt>{t("manage.fact.from")}</dt><dd>{facts.from === "room" ? t("manage.from.room", { who: facts.by ? names([facts.by]) : "", when: facts.at ? clock(facts.at) : "" }) : t(`manage.from.${facts.from}`)}</dd></div>
      </dl>
      {facts.from === "file" && <p className="small soft sealed"><FileLock2 className="i" aria-hidden="true" />{t("manage.inFile")}</p>}
      {name !== null && (
        <form className="field swap" onSubmit={async (e) => { e.preventDefault(); if (await manage({ kind: "rename_room", place: room.id, name: name.trim() })) setName(null); }}>
          <label htmlFor={`rn-${room.id}`}>{t("manage.renameLabel", { platform: platformName(room.platform ?? "") })}</label>
          <div className="r">
            <input id={`rn-${room.id}`} className="input" value={name} onChange={(e) => setName(e.target.value)} autoFocus autoComplete="off" />
            <button className="b pri" disabled={busy || !name.trim() || name.trim() === room.name}>{t("manage.rename")}</button>
          </div>
        </form>
      )}
      {removing && <Sure go={t("manage.remove")} busy={busy} onGo={() => { setRemoving(false); void manage({ kind: "remove_room", place: room.id }); }} onLeave={() => setRemoving(false)}>{t("manage.sure.remove", { room: room.name ?? t("room.unnamed") })}</Sure>}
      {failure}
      {can && name === null && !removing && (
        <div className="r">
          <button type="button" className="b sm" onClick={() => setName(room.name ?? "")}>{t("manage.rename")}</button>
          {facts.from === "room" && <button type="button" className="b bad sm" onClick={() => setRemoving(true)}>{t("manage.removeRoom")}</button>}
        </div>
      )}
    </div>
  );
}

/** Nora keeps nothing of a room she was not given, so there is no list to pick from: it is said in the room itself. */
function Another({ unit }: { unit: Place }) {
  const [copied, setCopied] = useState(false);
  const words = t("manage.registerWords", { unit: unit.name ?? "" });
  return (
    <section className="another">
      <h2>{t("manage.addRoom")}</h2>
      <p className="soft">{t("manage.addRoomNote")}</p>
      <button type="button" className="tell" onClick={() => void navigator.clipboard.writeText(words).then(() => { setCopied(true); setTimeout(() => setCopied(false), 2000); })}>
        <span>{words}</span>
        {copied ? <Check className="i" aria-hidden="true" /> : <Copy className="i" aria-hidden="true" />}
        <span className="sr" role="status">{t(copied ? "talk.copied" : "talk.copy")}</span>
      </button>
    </section>
  );
}
