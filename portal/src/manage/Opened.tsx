import { SegmentedControl, Switch } from "glisse";
import { X } from "lucide-react";
import { useState } from "react";
import type { Action, Managed, ManageOp, Place, Statement } from "../api/proposed";
import { Brand } from "../gate/Brand";
import { t, type MessageKey } from "../i18n";
import { platformName } from "../shell/people";
import { useMe } from "../shell/session";
import { clock } from "../time";
import { above, given, inTree, LOOKS_AFTER, may, on, states, toChoose, type Choice, type Who } from "./access";
import { called, GIVEN } from "./Board";
import { Sure, useManage } from "./parts";

const KEEPS: Record<(typeof LOOKS_AFTER)[number], { name: MessageKey; note: MessageKey }> = {
  manage_members: { name: "manage.keeps.members", note: "manage.keeps.membersNote" },
  manage_grants: { name: "manage.keeps.grants", note: "manage.keeps.grantsNote" },
  delegate: { name: "manage.keeps.delegate", note: "manage.keeps.delegateNote" },
};
type Asked = { at: string; text: string; go: string; ops: ManageOp[] };

/** One person, or anyone at all, opened in their row: what stands on each place, and what of it the one who asks may change. */
export function Opened({ who, member, unit, places, statements }: { who: Who; member: Managed | undefined; unit: Place; places: Place[]; statements: Statement[] }) {
  const { manage, busy, failure, still } = useManage();
  const [asked, setAsked] = useState<Asked | null>(null);
  const [last, setLast] = useState<string | null>(null);
  const me = useMe()?.person.id === who, anyone = who === "anyone";
  const name = anyone ? t("manage.anyone") : member?.person.name ?? "";
  const does = (at: string, ops: ManageOp[]) => { setAsked(null); setLast(at); void manage(ops); };
  const sure = (at: string) => (
    <>
      {asked?.at === at && <Sure go={asked.go} busy={busy} onGo={() => does(at, asked.ops)} onLeave={() => setAsked(null)}>{asked.text}</Sure>}
      {last === at && failure}
      {last === at && still && <p className="small" role="status">{t("manage.still")}</p>}
    </>
  );
  const choose = (place: Place, own: Statement[], choice: Choice) => {
    const { ops, listed } = toChoose(own, who, place, choice);
    if (listed) return setAsked({ at: place.id, ops, go: t("manage.shutHere"), text: t("manage.sure.listed", { name }) });
    if (choice === "shut" && place.kind !== "room") return setAsked({ at: place.id, ops, go: t("manage.shutHere"), text: t("manage.sure.out", { name, place: place.name ?? "" }) });
    does(place.id, ops);
  };
  const whole = on(statements, who, unit.id), direct = !!states(whole, "direct") && !states(whole, "direct", "deny");
  const keeps = unit.actions.includes("delegate") || LOOKS_AFTER.some((a) => states(whole, a));
  return (
    <div className={anyone ? "person1 alone swap" : "person1 swap"}>
      <div>
        <h3>{t("manage.where")}</h3>
        <ul className="where">
          {inTree(places, unit.parent).filter(({ place }) => !place.retired).map(({ place, depth }) => {
            const own = on(statements, who, place.id), stands = given(own);
            const choices: { value: Choice; label: React.ReactNode }[] = [{ value: "none", label: t("manage.choice.none") }, { value: "look", label: t("manage.choice.look") }, { value: "talk", label: t("manage.choice.talk") }];
            // Anyone at all can be let in and never shut out.
            if (!anyone) choices.push({ value: "shut", label: <><X className="i" aria-hidden="true" /><span className="sr">{t("manage.given.shut")}</span></> });
            return (
              <li key={place.id} style={{ paddingLeft: depth * 16 }}>
                <div className="one">
                  <div>
                    <b>{called(place)}</b>
                    <Notes own={own} places={places} />
                    {above(places, place).map((by) => ({ by, over: given(on(statements, who, by.id)) })).filter(({ over }) => over !== "none").map(({ by, over }) => (
                      <span className="small soft" key={by.id}>{t("manage.over", { what: t(GIVEN[over]), place: by.name ?? "" })}</span>
                    ))}
                  </div>
                  {may(place, "manage_grants") && !member?.suspended ? (
                    <SegmentedControl
                      aria-label={t("manage.givenAt", { name, place: place.name ?? "" })} aria-busy={busy} data-stands={stands}
                      value={stands === "speak" ? null : stands} onValueChange={(v) => { if (!busy && v !== stands) choose(place, own, v as Choice); }} items={choices}
                    />
                  ) : <span className={stands === "shut" ? "st refused" : "st"}>{t(GIVEN[stands])}</span>}
                </div>
                {sure(place.id)}
              </li>
            );
          })}
        </ul>
      </div>
      {!anyone && (
        <div>
          {member && member.accounts.length > 0 && (
            <section>
              <h3>{t("manage.accounts")}</h3>
              <ul className="accounts">{member.accounts.map((a) => <li key={a.platform + a.label} title={platformName(a.platform)}><Brand of={a.platform} />{a.label ?? platformName(a.platform)}</li>)}</ul>
            </section>
          )}
          {unit.primary && unit.actions.includes("manage_grants") && (
            <section>
              <Kept id="k-direct" name={t("manage.privately")} note={t("manage.privatelyNote", { name })} on={direct} fixed={!!member?.suspended || !may(unit, "manage_grants")} busy={busy} onChange={(to) => does("direct", ([
                [to && states(whole, "direct", "deny"), "retract_deny"], [to && !states(whole, "direct"), "allow"], [!to, "retract_allow"],
              ] as const).flatMap(([wanted, kind]) => (wanted ? [{ kind, subject: who, actions: ["direct"] as Action[], place: unit.id }] : [])))} />
              {sure("direct")}
            </section>
          )}
          {keeps && (
            <section>
              <h3>{t("manage.keeps", { unit: unit.name ?? "" })}</h3>
              {member?.ready === false && <p className="small">{t("manage.keeps.notReady", { name })}</p>}
              {LOOKS_AFTER.map((action) => {
                const held = !!states(whole, action) && !states(whole, action, "deny");
                return (
                  <Kept key={action} id={`k-${action}`} name={t(KEEPS[action].name)} note={t(KEEPS[action].note)} on={held} fixed={!!member?.suspended || !may(unit, "delegate")} busy={busy || (!held && member?.ready === false)} onChange={(to) => {
                    const ops: ManageOp[] = [{ kind: to ? "allow" : "retract_allow", subject: who, actions: [action], place: unit.id }];
                    if (!to && !me) return does("keeps", ops);
                    setAsked({ at: "keeps", ops, go: t(to ? "manage.keeps.give" : "manage.keeps.take"), text: to ? t(`manage.sure.${action}`, { name, unit: unit.name ?? "" }) : t("manage.sure.own") });
                  }} />
                );
              })}
              {sure("keeps")}
            </section>
          )}
        </div>
      )}
    </div>
  );
}

/** Where what stands on a place comes from and since when, and what of it is not as plain as the choice beside it. */
function Notes({ own, places }: { own: Statement[]; places: Place[] }) {
  const talk = own.filter((s) => s.action === "speak" || s.action === "view"), first = talk.find((s) => s.effect === "deny") ?? talk[0];
  if (!first) return null;
  const denied = talk.filter((s) => s.effect === "deny"), list = first.sources.find((s) => s.kind === "member_list");
  // Named only where it is another place's list, and one that the viewer manages.
  const from = places.find((p) => p.id === list?.resource && p.id !== first.place);
  return (
    <>
      {given(own) === "speak" && <span className="small">{t("manage.given.speak")}</span>}
      {denied.length === 1 && <span className="small">{t(denied[0]!.action === "speak" ? "manage.only.speak" : "manage.only.view")}</span>}
      <span className="small soft">{t(list ? (from ? "manage.fromListOf" : "manage.fromList") : first.effect === "deny" ? "manage.sinceShut" : "manage.since", { when: clock(first.since), place: from?.name ?? "" })}</span>
      {talk.some((s) => !s.in_force) && <span className="small soft">{t("manage.notYet")}</span>}
    </>
  );
}

/** Something somebody holds or does not: a switch, or in words where it is not the reader's to change. */
function Kept({ id, name, note, on, fixed, busy, onChange }: { id: string; name: string; note: string; on: boolean; fixed: boolean; busy: boolean; onChange: (on: boolean) => void }) {
  return (
    <div className="kept">
      <div><b id={id}>{name}</b><span className="small soft">{note}</span></div>
      {fixed ? <span className="st">{t(on ? "manage.yes" : "manage.no")}</span> : <Switch aria-labelledby={id} checked={on} disabled={busy} onCheckedChange={onChange} />}
    </div>
  );
}
