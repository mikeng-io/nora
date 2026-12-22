import { SegmentedControl, Switch } from "glisse";
import { Ban, Eye, MessageCircle, Minus, type LucideIcon } from "lucide-react";
import { useState, type KeyboardEvent } from "react";
import { readable, type Action, type Place, type Statement } from "../api/managed";
import type { Managed, ManageOp } from "../api/proposed";
import { Brand } from "../gate/Brand";
import { parts, t, type MessageKey } from "../i18n";
import { platformName } from "../shell/people";
import { useMe } from "../shell/session";
import { clock } from "../time";
import { above, ALLOWS, given, inTree, LOOKS_AFTER, may, states, toChoose, toMake, type Choice, type Stands, type Who } from "./access";
import { around, called, GIVEN, partly } from "./Board";
import { Sure, useManage } from "./parts";

const KEEPS: Record<(typeof LOOKS_AFTER)[number], { name: MessageKey; note: MessageKey }> = {
  manage_members: { name: "manage.keeps.members", note: "manage.keeps.membersNote" },
  manage_grants: { name: "manage.keeps.grants", note: "manage.keeps.grantsNote" },
  delegate: { name: "manage.keeps.delegate", note: "manage.keeps.delegateNote" },
};
/** What is asked where a member list holds what is to end, by the one action that would be denied for it. */
const BLOCKS: Partial<Record<Action, MessageKey>> = { speak: "manage.sure.listed.speak", view: "manage.sure.listed.view", direct: "manage.sure.listed.direct" };
const CHOICES: { value: Choice; Icon: LucideIcon; name: MessageKey }[] = [
  { value: "none", Icon: Minus, name: "manage.choice.none" }, { value: "look", Icon: Eye, name: "manage.choice.look" }, { value: "talk", Icon: MessageCircle, name: "manage.choice.talk" }, { value: "shut", Icon: Ban, name: "manage.given.shut" },
];
type Act = { ops: ManageOp[]; wanted: readonly Action[] };
type Asked = Act & { at: string; text: string; go: string | null; from: Element | null };

/** Moves along the choices and chooses none of them, for each changes what somebody may do. */
function along(e: KeyboardEvent<HTMLElement>) {
  const all = [...e.currentTarget.querySelectorAll<HTMLElement>("[role=radio]")], i = all.indexOf(e.target as HTMLElement);
  const to = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: -1 }[e.key];
  if (i < 0 || to === undefined) return;
  e.preventDefault();
  e.stopPropagation();
  all.at(to % all.length)!.focus();
}

/** One person, or anyone at all, opened in their row: what stands on each place, and what of it the one who asks may change. */
export function Opened({ who, member, unit, places, stands }: { who: Who; member: Managed | undefined; unit: Place; places: Place[]; stands: Stands }) {
  const { manage, busy, failure, still } = useManage();
  const [asked, setAsked] = useState<Asked | null>(null);
  const [last, setLast] = useState<string | null>(null);
  const me = useMe()?.person.id === who, anyone = who === "anyone", suspended = !!member?.suspended;
  const name = anyone ? t("manage.anyone") : member?.person.name ?? "";
  const does = (at: string, { ops, wanted }: Act) => { setAsked(null); setLast(at); void manage(ops, wanted); };
  const ask = (at: string, act: Act, text: string, go: string | null) => setAsked({ ...act, at, text, go, from: document.activeElement });
  /** Goes back to where it was asked from, for the question goes away with what was pressed in it. */
  const back = () => { if (asked?.from instanceof HTMLElement) asked.from.focus(); setAsked(null); };
  /** Ends what a member list holds only after that was said, for it takes a deny. */
  const blocked = (at: string, act: Act, blocks: Action[]) => ask(at, act, t((blocks.length === 1 && BLOCKS[blocks[0]!]) || "manage.sure.listed", { name }), t(blocks.length === 1 ? "manage.blockHere" : "manage.shutHere"));
  const sure = (at: string) => (
    <>
      {asked?.at === at && <Sure go={asked.go} busy={busy} onGo={() => { back(); does(at, asked); }} onLeave={back}>{asked.text}</Sure>}
      {last === at && failure}
      {last === at && still && <p className="small" role="status">{t("manage.still")}</p>}
    </>
  );
  const choose = (place: Place, choice: Choice) => {
    // Anyone is let in to talk and to nothing else: to let them look is a choice of its own.
    if (anyone) return does(place.id, { ops: toMake(stands(who, place.id), who, place.id, [["speak", choice === "talk" ? "allow" : "unset"]]).ops, wanted: choice === "talk" ? ["speak"] : [] });
    const { ops, blocks } = toChoose(stands(who, place.id), who, place, choice), act = { ops, wanted: ALLOWS[choice] };
    if (blocks.length) return blocked(place.id, act, blocks);
    // The list holds it and it is denied already, so there is nothing left to take back.
    if (!ops.length) return ask(place.id, act, t("manage.sure.listed.stays", { name }), null);
    if (choice === "shut" && place.kind !== "room") return ask(place.id, act, t("manage.sure.out", { name, place: place.name ?? "" }), t("manage.shutHere"));
    does(place.id, act);
  };
  const kept = (action: Action, place: Place, title: string, note: string) => {
    const own = stands(who, place.id).filter((s) => s.action === action), wide = above(places, place).map((by) => ({ by, own: stands(who, by.id).filter((s) => s.action === action) })).filter((w) => w.own.length);
    const all = [...own, ...wide.flatMap((w) => w.own)], on = !!states(all, action) && !states(all, action, "deny"), at = `${action}-${place.id}`;
    const keeps = LOOKS_AFTER.find((a) => a === action);
    // What stands on a place around this one is not changed here, and what is denied there cannot be given here.
    const fixed = suspended || wide.some((w) => states(w.own, action, "deny")) || (wide.length > 0 && !own.length) || !may(place, keeps ? "delegate" : "manage_grants");
    const turn = (to: boolean) => {
      if (busy) return;
      const { ops, blocks } = toMake(own, who, place.id, [[action, to ? "allow" : "unset"]]), act = { ops, wanted: to ? [action] : [] };
      if (blocks.length) return blocked(at, act, blocks);
      if (keeps && to) return ask(at, act, t(`manage.sure.${keeps}`, { name, unit: place.name ?? "" }), t("manage.keeps.give"));
      if (anyone && to) return ask(at, act, t("manage.sure.shown", { place: place.name ?? "" }), t("manage.showIt"));
      if (keeps && me) return ask(at, act, t("manage.sure.own", { unit: place.name ?? "" }), t("manage.keeps.take"));
      does(at, act);
    };
    return (
      <div key={at}>
        <div className="kept">
          <div>
            <b id={`k-${at}`}>{title}</b>{note && <span className="small soft">{note}</span>}
            <Since own={own} places={places} />
            {wide.map((w) => <span className="small soft" key={w.by.id}>{t("manage.over", { what: t(states(w.own, action, "deny") ? "manage.no" : "manage.yes"), place: w.by.name ?? "" })}</span>)}
          </div>
          {fixed ? <span className="st">{t(on ? "manage.yes" : "manage.no")}</span> : <Switch aria-labelledby={`k-${at}`} checked={on} aria-busy={busy} disabled={!!keeps && !on && member?.ready === false} onCheckedChange={turn} />}
        </div>
        {sure(at)}
      </div>
    );
  };
  // Who looks after a place is told only to those who choose it. What was given further in stands beside the place it was given for.
  const own = unit.actions.includes("delegate"), within = places.filter((p) => !p.retired && p.actions.includes("delegate") && above(places, p).includes(unit))
    .flatMap((p) => LOOKS_AFTER.filter((a) => stands(who, p.id).some((s) => s.action === a)).map((a) => kept(a, p, t(KEEPS[a].name), called(p))));
  const all = inTree(places, unit.parent).filter(({ place }) => !place.retired);
  // Anyone at all can be let in and never shut out, and to let them look is a choice of its own.
  const choices = CHOICES.filter(({ value }) => !anyone || value === "none" || value === "talk"), items = choices.map(({ value, Icon, name }) => ({ value, label: <span title={t(name)}><Icon className="i" aria-hidden="true" /><span className="sr">{t(name)}</span></span> }));
  const changes = !suspended && all.some(({ place }) => may(place, "manage_grants"));
  return (
    <div className="person1 swap">
      <div>
        <div className="key">
          <h3>{t("manage.where")}</h3>
          {changes && <ul aria-hidden="true">{choices.map(({ value, Icon, name }) => <li key={value} data-choice={value}><Icon className="i" />{t(name)}</li>)}</ul>}
        </div>
        <ul className="where">
          {all.map(({ place, depth }) => {
            const own = stands(who, place.id), is = given(own), about = [place, ...above(places, place)];
            // What anyone may do holds for this person as well, unless it is denied them or they are suspended.
            const open = anyone || suspended ? [] : about.flatMap((p) => stands("anyone", p.id)), mine = about.flatMap((p) => stands(who, p.id));
            const too = ([["speak", "manage.anyoneTalks"], ["view", "manage.anyoneLooks"]] as const).flatMap(([action, says]) => {
              const some = open.filter((s) => s.action === action && !states(mine, action, "deny"));
              return some.length ? [parts([t(says), !some.some((s) => s.in_force) && t("manage.notYet")])] : [];
            });
            const value = anyone ? (states(own, "speak") ? "talk" : "none") : choices.find((c) => c.value === is)?.value ?? null, choice = may(place, "manage_grants") && !suspended;
            // The choice is told by a mark alone, so what stands is said in words beside it. Of a shut-out the line about since when says it.
            const said = parts([choice && is !== "none" && is !== "shut" && t(GIVEN[is]), partly(own)]);
            return (
              <li key={place.id} style={{ paddingLeft: depth * 16 }}>
                <div className="one">
                  <div>
                    <b>{called(place)}</b>
                    {said && <span className="small">{said}</span>}
                    <Since own={own.filter((s) => s.action === "speak" || (s.action === "view" && !anyone))} places={places} />
                    {around(stands, who, places, place).map((line) => <span className="small soft" key={line}>{line}</span>)}
                    {too.map((line) => <span className="small soft" key={line}>{line}</span>)}
                  </div>
                  {!readable(place) ? <span className="st soft">{t("manage.notShown")}</span> : choice ? (
                    <div onKeyDownCapture={along}>
                      <SegmentedControl
                        aria-label={t("manage.givenAt", { name, place: place.name ?? "" })} aria-busy={busy} data-stands={is}
                        value={value} onValueChange={(v) => { if (!busy && v !== value) choose(place, v as Choice); }} items={items}
                      />
                    </div>
                  ) : <span className={is === "shut" ? "st refused" : "st"}>{t(GIVEN[is])}</span>}
                </div>
                {sure(place.id)}
              </li>
            );
          })}
        </ul>
      </div>
      {anyone ? (
        <div>
          <h3>{t("manage.shown")}</h3>
          <p className="small soft">{t("manage.shownNote")}</p>
          {all.filter(({ place }) => readable(place)).map(({ place }) => kept("view", place, called(place), ""))}
        </div>
      ) : (
        <div>
          {member && member.accounts.length > 0 && (
            <section>
              <h3>{t("manage.accounts")}</h3>
              <ul className="accounts">{member.accounts.map((a) => <li key={a.platform + a.label} title={platformName(a.platform)}><Brand of={a.platform} />{a.label ?? platformName(a.platform)}</li>)}</ul>
            </section>
          )}
          {unit.primary && unit.actions.includes("manage_grants") && <section>{kept("direct", unit, t("manage.privately"), t("manage.privatelyNote", { name }))}</section>}
          {(own || within.length > 0) && (
            <section>
              <h3>{t("manage.keeps", { unit: unit.name ?? "" })}</h3>
              {member?.ready === false && <p className="small">{t("manage.keeps.notReady", { name })}</p>}
              {own && LOOKS_AFTER.map((action) => kept(action, unit, t(KEEPS[action].name), t(KEEPS[action].note)))}
              {within}
            </section>
          )}
        </div>
      )}
    </div>
  );
}

/** Where what stands comes from and since when, a deny before all else, and whether it is in force. */
function Since({ own, places }: { own: Statement[]; places: Place[] }) {
  const first = own.find((s) => s.effect === "deny") ?? own[0];
  if (!first) return null;
  const list = first.sources.find((s) => s.kind === "member_list");
  // Named only where it is another place's list, and one that the viewer manages.
  const from = places.find((p) => p.id === list?.resource && p.id !== first.resource);
  return (
    <>
      <span className="small soft">{t(list ? (from ? "manage.fromListOf" : "manage.fromList") : first.effect === "deny" ? "manage.sinceShut" : "manage.since", { when: clock(first.since), place: from?.name ?? "" })}</span>
      {own.some((s) => !s.in_force) && <span className="small">{t("manage.notYet")}</span>}
    </>
  );
}
