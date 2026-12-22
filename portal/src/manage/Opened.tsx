import { SegmentedControl, Switch } from "glisse";
import { UserRoundX } from "lucide-react";
import { useState } from "react";
import type { Action, ManageOp, Member, Place } from "../api/proposed";
import { Brand } from "../gate/Brand";
import { t, type MessageKey } from "../i18n";
import { platformName, useNames } from "../shell/people";
import { useMe } from "../shell/session";
import { inTree, letBack, levelOf, LOOKS_AFTER, may, toChoose, verdict, why, type Choice } from "./access";
import { LEVEL } from "./Board";
import { Sure, useManage, useWhy } from "./parts";

const KEEPS: Record<(typeof LOOKS_AFTER)[number], { name: MessageKey; note: MessageKey }> = {
  manage_members: { name: "manage.keeps.members", note: "manage.keeps.membersNote" },
  manage_grants: { name: "manage.keeps.grants", note: "manage.keeps.grantsNote" },
  delegate: { name: "manage.keeps.delegate", note: "manage.keeps.delegateNote" },
};
type Asked = { at: string; text: string; go: string; ops: ManageOp[] };

/** One person, opened in their row: where they may do what and why, and what the one who asks may change of it. */
export function Opened({ member, unit, places }: { member: Member; unit: Place; places: Place[] }) {
  const { manage, busy, failure } = useManage();
  const [asked, setAsked] = useState<Asked | null>(null);
  const [last, setLast] = useState<string | null>(null);
  const names = useNames(), whys = useWhy(places);
  const me = useMe()?.person.id === member.person.id;
  const name = member.person.name, person = member.person.id;
  const does = (at: string, ops: ManageOp[]) => { setAsked(null); setLast(at); void manage(...ops); };
  const sure = (at: string) => (
    <>
      {asked?.at === at && <Sure go={asked.go} busy={busy} onGo={() => does(at, asked.ops)} onLeave={() => setAsked(null)}>{asked.text}</Sure>}
      {last === at && failure}
    </>
  );
  const choose = (place: Place, choice: Choice) => {
    const { ops, against } = toChoose(member, place.id, choice);
    if (!against.length) return does(place.id, ops);
    setAsked({ at: place.id, ops, go: t("manage.shutHere"), text: t("manage.stillMay", { name, why: whys(against, place.id)[0]! }) });
  };
  const outOfAll = levelOf(member.verdicts, unit.id) === "shut";
  const grants = may(unit, "manage_grants"), direct = verdict(member.verdicts, unit.id, "direct");
  return (
    <div className="person1 swap">
      <div>
        <h3>{t("manage.where")}</h3>
        <ul className="where">
          {inTree(places).map(({ place, depth }) => {
            const level = levelOf(member.verdicts, place.id), back = letBack(member, place.id), can = may(place, "manage_grants") && !member.suspended;
            return (
              <li key={place.id} style={{ paddingLeft: depth * 20 }}>
                <div className="one">
                  <div>
                    <b>{place.kind === "room" ? place.name ?? t("room.unnamed") : t("manage.allOf", { place: place.name ?? "" })}</b>
                    {level === "speak" && <span className="small">{t(LEVEL.speak)}</span>}
                    {whys(why(member.verdicts, place.id), place.id).map((line) => <span className="small soft" key={line}>{line}</span>)}
                  </div>
                  {level === "shut" || !can ? <span className={level === "shut" ? "st refused" : "st"}>{t(LEVEL[level])}</span> : (
                    <SegmentedControl
                      aria-label={t("manage.mayAt", { name, place: place.name ?? "" })} aria-busy={busy}
                      value={level === "speak" ? null : level} onValueChange={(v) => { if (!busy && v !== level) choose(place, v as Choice); }}
                      items={[{ value: "none", label: t("manage.choice.none") }, { value: "look", label: t("manage.choice.look") }, { value: "talk", label: t("manage.choice.talk") }]}
                    />
                  )}
                  {can && back.length > 0 && !(place.kind === "unit") && <button type="button" className="b sm" disabled={busy} onClick={() => does(place.id, back)}>{t("manage.letBack")}</button>}
                </div>
                {sure(place.id)}
              </li>
            );
          })}
        </ul>
      </div>
      <div>
        <section>
          <h3>{t("manage.accounts")}</h3>
          <ul className="accounts">{member.accounts.map((a) => <li key={a.platform + a.label} title={platformName(a.platform)}><Brand of={a.platform} />{a.label ?? platformName(a.platform)}</li>)}</ul>
        </section>
        {unit.primary && grants && (
          <section>
            <Kept id="k-direct" name={t("manage.privately")} note={t("manage.privatelyNote", { name })} on={direct?.allowed ?? false} busy={busy || outOfAll || member.suspended} onChange={(on) => does("direct", on
              ? [...(direct && !direct.allowed ? [{ kind: "retract_deny" as const, person, actions: ["direct"] as Action[], place: unit.id }] : []), { kind: "allow", person, actions: ["direct"], place: unit.id }]
              : [{ kind: "retract_allow", person, actions: ["direct"], place: unit.id }])} />
            {sure("direct")}
          </section>
        )}
        {(may(unit, "delegate") || LOOKS_AFTER.some((a) => verdict(member.verdicts, unit.id, a)?.allowed)) && (
          <section>
            <h3>{t("manage.keeps", { unit: unit.name ?? "" })}</h3>
            {LOOKS_AFTER.map((action) => {
              const held = verdict(member.verdicts, unit.id, action), on = held?.allowed ?? false, { name: called, note } = KEEPS[action];
              return (
                <Kept key={action} id={`k-${action}`} name={t(called)} note={on ? whys(held!.because, unit.id).join(t("join.parts")) : t(note)} on={on} busy={busy || member.suspended || !may(unit, "delegate")} onChange={(to) => {
                  const ops: ManageOp[] = [{ kind: to ? "allow" : "retract_allow", person, actions: [action], place: unit.id }];
                  if (!to && !me) return does("keeps", ops);
                  setAsked({ at: "keeps", ops, go: t(to ? "manage.keeps.give" : "manage.keeps.take"), text: to ? t(`manage.sure.${action}`, { name, unit: unit.name ?? "" }) : t("manage.sure.own") });
                }} />
              );
            })}
            {sure("keeps")}
          </section>
        )}
        {grants && !me && (
          <section>
            {outOfAll
              ? <button type="button" className="b sm" disabled={busy} onClick={() => does("out", letBack(member, unit.id))}>{t("manage.letBackAll", { place: unit.name ?? "" })}</button>
              : <button type="button" className="b bad sm" disabled={busy} onClick={() => setAsked({ at: "out", go: t("manage.shutOut"), text: t("manage.sure.out", { name, unit: unit.name ?? "" }), ops: [{ kind: "deny", person, actions: unit.primary ? ["view", "speak", "direct"] : ["view", "speak"], place: unit.id }] })}>
                  <UserRoundX className="i" aria-hidden="true" />{t("manage.shutOutOf", { name: names([member.person], true), unit: unit.name ?? "" })}
                </button>}
            {sure("out")}
          </section>
        )}
      </div>
    </div>
  );
}

function Kept({ id, name, note, on, busy, onChange }: { id: string; name: string; note: string; on: boolean; busy: boolean; onChange: (on: boolean) => void }) {
  return (
    <div className="kept">
      <div><b id={id}>{name}</b><span className="small soft">{note}</span></div>
      <Switch aria-labelledby={id} checked={on} disabled={busy} onCheckedChange={onChange} />
    </div>
  );
}
