import { SegmentedControl } from "glisse";
import { useState } from "react";
import type { Place, SeenAccount } from "../api/proposed";
import { Brand } from "../gate/Brand";
import { parts, t, tn } from "../i18n";
import { platformName } from "../shell/people";
import { age } from "../time";
import { may } from "./access";
import { useManage } from "./parts";

/** Accounts seen in this unit's rooms that belong to nobody Nora knows. */
export function Newcomers({ seen, unit, places }: { seen: SeenAccount[]; unit: Place; places: Place[] }) {
  const [open, setOpen] = useState<string | null>(null);
  return (
    <section className="blk newcomers">
      <h2>{tn("manage.seen", seen.length)}</h2>
      <p className="small soft">{t("manage.seenNote")}</p>
      <ul>{seen.map((s) => <Newcomer key={s.id} seen={s} unit={unit} room={places.find((p) => p.id === s.room)} open={open === s.id} onOpen={(to) => setOpen(to ? s.id : null)} />)}</ul>
    </section>
  );
}

function Newcomer({ seen, unit, room, open, onOpen }: { seen: SeenAccount; unit: Place; room: Place | undefined; open: boolean; onOpen: (open: boolean) => void }) {
  const { manage, busy, failure } = useManage();
  const [name, setName] = useState(seen.label);
  const [everywhere, setEverywhere] = useState("room");
  const [talks, setTalks] = useState("talk");
  const at = everywhere === "all" || !room ? unit : room, allows = may(at, "manage_grants");
  return (
    <li className="newcomer" data-open={open || undefined}>
      <span className="tile"><Brand of={seen.platform} /></span>
      <div>
        <b>{seen.label}</b>
        <span className="small soft">{parts([room ? t("manage.seenIn", { room: room.name ?? t("room.unnamed") }) : platformName(seen.platform), age(seen.since)])}</span>
      </div>
      {!open && <button type="button" className="b sm" onClick={() => onOpen(true)}>{t("manage.letIn")}</button>}
      {open && (
        <form className="swap" onSubmit={(e) => {
          e.preventDefault();
          void manage({ kind: "register", account: seen.id, name: name.trim() }, ...(allows ? [({ subject }: { subject?: string }) => ({ kind: "allow" as const, person: subject ?? "", actions: talks === "talk" ? (["view", "speak"] as const).slice() : (["view"] as const).slice(), place: at.id })] : []));
        }}>
          <div className="field">
            <label htmlFor={`name-${seen.id}`}>{t("manage.newName")}</label>
            <input id={`name-${seen.id}`} className="input" value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" />
          </div>
          {allows && (
            <div className="picks">
              <SegmentedControl aria-label={t("manage.may")} value={talks} onValueChange={setTalks} items={[{ value: "look", label: t("manage.choice.look") }, { value: "talk", label: t("manage.choice.talk") }]} />
              {room && may(unit, "manage_grants") && <SegmentedControl aria-label={t("manage.where")} value={everywhere} onValueChange={setEverywhere} items={[{ value: "room", label: t("manage.onlyHere") }, { value: "all", label: t("manage.allOf", { place: unit.name ?? "" }) }]} />}
            </div>
          )}
          <p className="small soft">{t("manage.newNote")}</p>
          {failure}
          <div className="r">
            <button className="b pri sm" disabled={busy || !name.trim()}>{t("manage.letInGo", { name: name.trim() || seen.label })}</button>
            <button type="button" className="b q sm" onClick={() => onOpen(false)}>{t("manage.notNow")}</button>
          </div>
        </form>
      )}
    </li>
  );
}
