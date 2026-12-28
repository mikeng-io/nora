import { Ban, Eye, MessageCircle, Minus, type LucideIcon } from "lucide-react";
import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { Switch } from "@portal/ui/switch";
import { ToggleGroup, ToggleGroupItem } from "@portal/ui/toggle-group";
import { Button } from "@portal/ui/button";
import { readable, type Action, type Place, type Somebody, type Statement } from "../api/managed";
import { Brand } from "../gate/Brand";
import { listed, parts, t, type MessageKey } from "../i18n";
import { useOver } from "../panel/over";
import { Placed } from "../panel/Placed";
import { p as say, type Word } from "../panel/words";
import { hue, nameOf as personOf, platformName } from "../shell/people";
import { onPhone } from "../shell/phone";
import { useMe } from "../shell/session";
import { clock } from "../time";
import { above, ALLOWS, allows, effective, given, inTree, keepsOn, knowsRooms, looksAfter, pending, seen, states, toChoose, toMake, type Choice, type Stands, type Who } from "./access";
import { around, called, GIVEN, keptBy, nameOf, notYet, partly, told } from "./Board";
import { Changes } from "./Changes";
import { letIn, spots, standing, type There } from "./there";
import { Sure, toNew, useManage, type Plan } from "./parts";

/** What somebody may be given to look after a place by: what it is, what comes with it, and what is said before it is given. */
type Keeps = { name: () => string; note: () => string; sure: (who: { name: string; unit: string }) => string };
const KEEPS: Partial<Record<string, Keeps>> = {
  manage_members: { name: () => t("manage.keeps.members"), note: () => t("manage.keeps.membersNote"), sure: (who) => t("manage.sure.manage_members", who) },
  manage_grants: { name: () => t("manage.keeps.grants"), note: () => t("manage.keeps.grantsNote"), sure: (who) => t("manage.sure.manage_grants", who) },
  manage_rooms: { name: () => say("keeps.rooms"), note: () => say("keeps.roomsNote"), sure: (who) => say("keeps.rooms.sure", who) },
  manage_settings: { name: () => t("manage.keeps.settings"), note: () => say("keeps.settingsNote"), sure: (who) => say("keeps.settings.sure", who) },
  manage_credentials: { name: () => t("manage.keeps.credentials"), note: () => say("keeps.credentialsNote"), sure: (who) => say("keeps.credentials.sure", who) },
  delegate: { name: () => t("manage.keeps.delegate"), note: () => say("keeps.delegateNote"), sure: (who) => t("manage.sure.delegate", who) },
};
/** The end of an address that leads to what somebody was given of the whole of Nora. */
const OF_WHOLE = "#instance";
export const keepName = (action: Action) => KEEPS[action]!.name();
/** What is asked where a member list holds what is to end, by the one action that would be denied for it. */
const BLOCKS: Partial<Record<Action, MessageKey>> = { speak: "manage.sure.listed.speak", view: "manage.sure.listed.view", direct: "manage.sure.listed.direct" };
const OWN_BLOCKS: typeof BLOCKS = { speak: "manage.sure.own.listed.speak", view: "manage.sure.own.listed.view", direct: "manage.sure.own.listed.direct" };
const CHOICES: { value: Choice; Icon: LucideIcon; name: MessageKey }[] = [
  { value: "none", Icon: Minus, name: "manage.choice.none" }, { value: "look", Icon: Eye, name: "manage.choice.look" }, { value: "talk", Icon: MessageCircle, name: "manage.choice.talk" }, { value: "shut", Icon: Ban, name: "manage.given.shut" },
];
/** What each of them means, for where there is room to say it. To let anyone talk shows them nothing. */
const MEANS: Record<Choice, Word> = { none: "give.none", look: "give.look", talk: "give.talk", shut: "give.shut" };
/** What is asked about, with what is said of it besides. `ends`: what it was asked from goes away once it is done. `to`: what was chosen, to show it as such until it is done or left. */
type Asked = { plan: Plan; ends: boolean; to?: Choice | boolean | undefined; at: string; text: string | null; go: string | null; from: Element | null };

/** One person, or anyone at all, opened in their row: what stands on each place, and what of it the one who asks may change. `able` is whether they have the proof that a change takes. */
export function Opened({ who, member, unit, places, stands, able }: { who: Who; member: Somebody | undefined; unit: Place; places: Place[]; stands: Stands; able: boolean }) {
  const { manage, busy, failure, still } = useManage();
  const [asked, setAsked] = useState<Asked | null>(null);
  /** On a phone each place is a row, and what can be chosen there opens from below. */
  const phone = onPhone.use(), [done, setDone] = useState<string | null>(null), refused = useRef(false);
  const box = useRef<HTMLDivElement>(null), answer = useRef<HTMLDivElement>(null), whole = useRef<HTMLElement>(null);
  // The page of the instance leads to what stands on it, which is below all the rooms.
  useEffect(() => { if (location.hash === OF_WHOLE) whole.current?.scrollIntoView?.({ block: "center" }); }, []);
  const [last, setLast] = useState<string | null>(null);
  /** Why it was not done is said until it is left, and that Nora finishes it herself for as long as she does. */
  const sheet = useOver({ held: busy, drop: () => { setAsked(null); if (refused.current) setLast(null); } });
  const me = useMe()?.person.id === who, anyone = who === "anyone", suspended = !!member?.suspended;
  const name = anyone ? t("manage.anyone") : member ? personOf(member) : "";
  const shut: MessageKey = me ? "manage.shutOwn" : "manage.shutHere";
  /** The places where Nora has begun a change that she finishes by herself. None is made there meanwhile, for she would not take it. */
  const [held, setHeld] = useState<ReadonlySet<string>>(new Set());
  const may = (place: Place, action: Place["actions"][number]) => able && !held.has(place.id) && place.actions.includes(action);
  /** What a change is chosen with. A press with the mouse need not take the keyboard along, so it is looked for by where it stands. */
  const control = (at: string) => {
    const there = [...box.current!.querySelectorAll<HTMLElement>("[data-at]")].find((e) => e.dataset.at === at), now = document.activeElement;
    return there?.contains(now) ? now : there?.querySelector("[role=switch], [aria-pressed=true]") ?? there?.querySelector("[aria-pressed]") ?? null;
  };
  const chose = useRef<Asked["to"]>(undefined);
  const ask = (at: string, plan: Plan, text: string | null, go: string | null, ends = false, from = phone ? null : control(at)) => { setDone(null); setAsked({ plan, ends, at, text, go, from, to: chose.current }); };
  const does = async ({ at, plan, ends, from }: Asked) => {
    setLast(at);
    const end = await manage(plan);
    // What was asked from below stands there until it is answered.
    refused.current = end === null;
    if (phone) { setAsked(null); if (end === "done") { setDone(at); sheet.done(); } }
    if (end === "last") return ask(at, { ...plan, confirmed: true }, t("manage.sure.own.last", { unit: nameOf(plan.place) }), t("manage.keeps.takeLast"), true, from);
    if (end && typeof end === "object") return ask(at, end, t("manage.sure.theirs", { name }), t("manage.keeps.give"), false, from);
    if (end === "finishing") flushSync(() => setHeld((was) => new Set(was).add(plan.place.id)));
    // The keyboard stays by what was said of it. What it was on goes with one's own right, or while Nora finishes.
    if (phone) return;
    if (end === "done" && ends) box.current?.closest("tr")?.previousElementSibling?.querySelector("button")?.focus();
    else if (document.activeElement === document.body) (from instanceof HTMLElement && from.isConnected ? from : answer.current)?.focus();
  };
  /** Goes back to where it was asked from, for the question goes away with what was pressed in it. */
  const back = () => { if (phone) return sheet.close(); if (asked?.from instanceof HTMLElement) asked.from.focus(); setAsked(null); };
  /** Ends what a member list holds only after that was said, for it takes a deny. */
  const blocked = (at: string, act: Plan, blocks: Action[]) => ask(at, act, t((blocks.length === 1 && (me ? OWN_BLOCKS : BLOCKS)[blocks[0]!]) || (me ? "manage.sure.own.listed" : "manage.sure.listed"), { name }), t(blocks.length === 1 ? "manage.blockHere" : shut));
  const sure = (at: string) => (
    <>
      {asked?.at === at && <Sure key={asked.plan.proofs ? "theirs" : String(asked.plan.confirmed)} plan={asked.plan} places={places} name={name} go={asked.go} busy={busy} held={phone} onGo={(theirs) => { if (!phone) back(); void does(theirs ? { ...asked, plan: { ...asked.plan, theirs } } : asked); }} onLeave={back}>{asked.text}</Sure>}
      {last === at && <div ref={answer} tabIndex={-1}>{failure}</div>}
      {last === at && still && <p className="small" role="status">{still}</p>}
    </>
  );
  /** What a change is done with. From below it is saved, as everything there is. */
  const change = phone ? say("do.save") : t("manage.changeIt");
  const choose = (place: Place, choice: Choice) => {
    chose.current = choice;
    const own = stands(who, place.id), revision = seen(own);
    // Anyone is let in to talk and to nothing else: to let them look is a choice of its own.
    if (anyone) return ask(place.id, { place, revision, ops: toMake(own, who, place.id, [["speak", choice === "talk" ? "allow" : "unset"]]).ops, wanted: choice === "talk" ? ["speak"] : [] }, choice === "talk" ? t("manage.sure.anyone") : null, change);
    const { ops, blocks } = toChoose(own, who, place, choice), act: Plan = { place, revision, ops, wanted: ALLOWS[choice] };
    if (blocks.length) return blocked(place.id, act, blocks);
    // The list holds it and it is denied already, so there is nothing left to take back.
    if (!ops.length) return ask(place.id, act, t(me ? "manage.sure.own.stays" : "manage.sure.listed.stays", { name }), null);
    if (choice === "shut" && place.kind !== "room") return ask(place.id, act, t(me ? "manage.sure.own.out" : "manage.sure.out", { name, place: nameOf(place) }), phone ? change : t(shut));
    ask(place.id, act, me ? t("manage.sure.you") : null, change);
  };
  /** What a row on a phone has whatever it is of. */
  const row = (at: string) => ({ id: at, sheet, saved: done === at && (still ? <span className="small">{still}</span> : true), asks: sure(at) });
  const inOne = (rows: ReactNode) => (phone ? <ul className="cp-lines">{rows}</ul> : rows);
  const kept = (action: Action, place: Place, title: string, note: string) => {
    const own = stands(who, place.id).filter((s) => s.action === action), wide = above(places, place).map((by) => ({ by, own: stands(who, by.id).filter((s) => s.action === action) })).filter((w) => w.own.length);
    const all = [...own, ...wide.flatMap((w) => w.own)], on = !!states(all, action) && !states(all, action, "deny"), at = `${action}-${place.id}`;
    const keeps = KEEPS[action];
    // What stands on a place around this one is not changed here, and what is denied there cannot be given here.
    // Nobody gives themselves a management action, not even one that they gave up a moment ago.
    const others = !!keeps && me && !on;
    const fixed = suspended || others || wide.some((w) => states(w.own, action, "deny")) || (wide.length > 0 && !own.length) || !may(place, keeps ? "delegate" : "manage_grants");
    const turn = (to: boolean) => {
      if (busy) return;
      chose.current = to;
      const { ops, blocks } = toMake(own, who, place.id, [[action, to ? "allow" : "unset"]]), act: Plan = { place, revision: seen(stands(who, place.id)), ops, wanted: to ? [action] : [] };
      if (blocks.length) return blocked(at, act, blocks);
      if (keeps && to) return ask(at, act, keeps.sure({ name, unit: nameOf(place) }), t("manage.keeps.give"));
      if (anyone && to) return ask(at, act, t("manage.sure.shown", { place: nameOf(place) }), t("manage.showIt"));
      if (keeps && me) return ask(at, act, t("manage.sure.own", { unit: nameOf(place) }), t("manage.keeps.take"), true);
      ask(at, act, me ? t("manage.sure.you") : null, change);
    };
    const wider = wide.map((w) => <span className="small soft" key={w.by.id}>{t("manage.over", { what: t(states(w.own, action, "deny") ? "manage.no" : "manage.yes"), place: nameOf(w.by) })}</span>);
    if (phone) return (
      <Placed key={at} {...row(at)} name={title} holds={<span className={on ? "st" : "st soft"}>{t(on ? "manage.yes" : "manage.no")}</span>} {...(!fixed && { turn: { is: on, meant: asked?.at === at && typeof asked.to === "boolean" ? asked.to : on }, onTurn: (to: boolean) => { if (to === on) setAsked(null); else turn(to); }, off: !!keeps && !on && member?.ready === false })}
        says={parts(wide.map((w) => t("manage.over", { what: t(states(w.own, action, "deny") ? "manage.no" : "manage.yes"), place: nameOf(w.by) })))}
        about={<div className="cp-known">{note && <p className="soft">{note}</p>}{others && able && <span className="small">{t("manage.keeps.byOthers")}</span>}<Since own={own} places={places} />{wider}</div>} />
    );
    return (
      <div key={at} data-at={at}>
        <div className="kept">
          <div>
            <b id={`k-${at}`}>{title}</b>{note && <span className="small soft">{note}</span>}
            {others && able && <span className="small">{t("manage.keeps.byOthers")}</span>}
            <Since own={own} places={places} />
            {wider}
          </div>
          {fixed ? <span className="st">{t(on ? "manage.yes" : "manage.no")}</span> : <Switch nativeButton render={<button type="button" />} aria-labelledby={`k-${at}`} checked={on} aria-busy={busy} disabled={!!keeps && !on && member?.ready === false} onCheckedChange={turn} />}
        </div>
        {sure(at)}
      </div>
    );
  };
  // Who looks after a place is told only to those who choose it. What was given further in stands beside the place it was given for.
  const own = unit.actions.includes("delegate"), within = places.filter((p) => !p.retired && p.actions.includes("delegate") && above(places, p).includes(unit))
    .flatMap((p) => keepsOn(p, true).filter((a) => stands(who, p.id).some((s) => s.action === a)).map((a) => kept(a, p, keepName(a), called(p))));
  // Two of them stand on the instance alone, and each of the rest reaches from there into every group.
  const rooms = knowsRooms(places), top = anyone ? undefined : places.find((p) => p.kind === "instance" && p.id !== unit.id && p.actions.includes("delegate")), all4 = (place: Place) => keepsOn(place, rooms).map((action) => kept(action, place, keepName(action), KEEPS[action]!.note()));
  const all = inTree(places, unit.parent).filter(({ place }) => !place.retired);
  // Anyone at all can be let in and never shut out, and to let them look is a choice of its own.
  const choices = CHOICES.filter(({ value }) => !anyone || value === "none" || value === "talk");
  // What anyone may do holds for this person as well, unless it is denied them or they are suspended.
  const besides = (place: Place) => {
    const about = [place, ...above(places, place)], open = anyone || suspended ? [] : about.flatMap((p) => stands("anyone", p.id)), mine = about.flatMap((p) => stands(who, p.id));
    return ([["speak", "manage.anyoneTalks"], ["view", "manage.anyoneLooks"]] as const).flatMap(([action, says]) => {
      const some = open.filter((s) => s.action === action && !states(mine, action, "deny"));
      return some.length ? [parts([t(says), !some.some((s) => s.in_force) && t("manage.notYet")])] : [];
    });
  };
  const talk = (place: Place) => stands(who, place.id).filter((s) => s.action === "speak" || s.action === "view");
  const where = useApart(all, (place) => place.id === unit.id || !readable(place) || talk(place).length > 0 || besides(place).join() !== places.filter((p) => p.id === place.parent).flatMap(besides).join());
  // Of anyone at all it is also told where they were shown what is there.
  const shown = useApart(anyone ? all.filter(({ place }) => readable(place)) : NONE, (place) => place.id === unit.id || stands(who, place.id).some((s) => s.action === "view"));
  const list = useRef<HTMLUListElement>(null), sights = useRef<HTMLHeadingElement>(null);
  /** The places that say nothing of their own, in one line. */
  const alike = ({ rest, show }: ReturnType<typeof useApart>, then: () => void) => rest.length > 0 && (
    <li className="cp-alike">
      <span className="small soft">{rest.length > NAMED ? say("where.restMany", { count: rest.length }) : say("where.rest", { places: listed(rest.map((place) => (place.kind === "room" ? told(places, place) : called(place)))) })}</span>
      <Button type="button" variant="link" size="xs" onClick={() => { flushSync(show); then(); }}>{say("where.showRest")}</Button>
    </li>
  );
  return (
    <div className="person1 swap" ref={box} style={anyone ? undefined : ({ "--h": hue(who) } as CSSProperties)}>
      {!suspended && <Sum who={who} member={member} unit={unit} places={places} stands={stands} />}
      <div>
        <h3>{t("manage.where")}</h3>
        <ul className={phone ? "cp-lines" : "where"} ref={list} tabIndex={-1}>
          {where.apart.map(({ place, depth }) => {
            const own = stands(who, place.id), is = given(own), too = besides(place);
            const value = anyone ? (states(own, "speak") ? "talk" : "none") : choices.find((c) => c.value === is)?.value ?? null, choice = may(place, "manage_grants") && !suspended;
            // The choice is told by a mark alone, so what stands is said in words beside it. Of a shut-out the line about since when says it.
            if (phone) {
              const all = standing(stands, who, places, place), comes = given(all), wide = around(stands, who, places, place), chosen = asked?.at === place.id && typeof asked.to === "string" ? asked.to : value, stood = own.filter((s) => s.action === "speak" || (s.action === "view" && !anyone));
              return (
                <Placed key={place.id} {...row(place.id)} name={called(place)} deep={depth} says={parts([since(stood, places), notYet(stood), ...(own.length ? [] : wide), ...(comes === "none" ? too : [])])}
                  holds={!readable(place) ? <span className="st soft">{t("manage.notShown")}</span> : <span className={comes === "none" ? "st soft" : allows(comes) ? "st" : "st refused"}>{parts([t(GIVEN[comes]), partly(all)])}</span>}
                  about={(stood.length > 0 || wide.length > 0 || too.length > 0) && <div className="cp-known"><Since own={stood} places={places} />{[...wide, ...too].map((line) => <span className="small soft" key={line}>{line}</span>)}</div>}
                  {...(readable(place) && choice && { choices: choices.map(({ value: v, name }) => ({ value: v, name: t(name), note: say(anyone && v === "talk" ? "give.anyone" : MEANS[v]) })), value: chosen, onChoose: (to: Choice) => { if (busy) return; if (to === value) setAsked(null); else choose(place, to); } })} />
              );
            }
            const said = parts([choice && is !== "none" && is !== "shut" && t(GIVEN[is]), partly(own)]);
            return (
              <li key={place.id} data-at={place.id} style={{ paddingLeft: depth * 16 }}>
                <div className="placed">
                  <div>
                    <b>{called(place)}</b>
                    {said && <span className="small">{said}</span>}
                    <Since own={own.filter((s) => s.action === "speak" || (s.action === "view" && !anyone))} places={places} />
                    {around(stands, who, places, place).map((line) => <span className="small soft" key={line}>{line}</span>)}
                    {too.map((line) => <span className="small soft" key={line}>{line}</span>)}
                  </div>
                  {!readable(place) ? <span className="st soft">{t("manage.notShown")}</span> : choice ? (
                    // A press only asks: what is shown as chosen is what Nora says stands, and the arrows move without choosing.
                    // Tab always comes to that one, and not to where the arrows left off, for a press there would ask for something else.
                    <ToggleGroup aria-label={t("manage.givenAt", { name, place: nameOf(place) })} aria-busy={busy} data-stands={is} value={value ? [value] : []} onValueChange={([to]) => { if (!busy && to) choose(place, to as Choice); }}>
                      {choices.map(({ value: v, Icon, name }) => <ToggleGroupItem key={v} value={v} tabIndex={v === (value ?? choices[0]!.value) ? 0 : -1} title={say(anyone && v === "talk" ? "give.anyone" : MEANS[v])}><Icon className="i" aria-hidden="true" />{t(name)}</ToggleGroupItem>)}
                    </ToggleGroup>
                  ) : <span className={is === "shut" ? "st refused" : is === "none" ? "st soft" : "st"}>{t(is === "none" && (around(stands, who, places, place).length || too.length) ? "manage.given.here" : GIVEN[is])}</span>}
                </div>
                {sure(place.id)}
              </li>
            );
          })}
          {alike(where, () => list.current?.focus())}
        </ul>
      </div>
      {anyone ? (
        <div>
          <h3 ref={sights} tabIndex={-1}>{t("manage.shown")}</h3>
          <p className="small soft">{t("manage.shownNote")}</p>
          {inOne(<>{shown.apart.map(({ place }) => kept("view", place, called(place), ""))}{phone ? alike(shown, () => sights.current?.focus()) : shown.rest.length > 0 && <ul>{alike(shown, () => sights.current?.focus())}</ul>}</>)}
          <Changes who={who} unit={unit} places={places} />
        </div>
      ) : (
        <div>
          {member && member.accounts.length > 0 && (
            <section>
              <h3>{t("manage.accounts")}</h3>
              <ul className="accounts">{member.accounts.map((a) => <li key={a.platform} title={platformName(a.platform)}><Brand of={a.platform} />{a.label ?? (a.phone_ends ? t("manage.phoneEnds", { digits: a.phone_ends }) : platformName(a.platform))}</li>)}</ul>
            </section>
          )}
          {unit.primary && unit.actions.includes("manage_grants") && <section className="alone">{inOne(kept("direct", unit, t("manage.privately"), t(me ? "manage.privatelyOwn" : "manage.privatelyNote", { name })))}</section>}
          {(own || within.length > 0) && (
            <section>
              <h3>{t("manage.keeps", { unit: nameOf(unit) })}</h3>
              {member?.ready === false && <p className="small">{t(me ? "manage.keeps.notReadyOwn" : places.some((p) => looksAfter(stands, who, places, p)) ? "manage.keeps.notReadyAtHost" : "manage.keeps.notReady", { name })}</p>}
              {inOne(<>{own && all4(unit)}{within}</>)}
            </section>
          )}
          <Changes who={who} unit={unit} places={places} />
        </div>
      )}
      {top && <section className="cp-whole" ref={whole}><h3>{t("manage.keeps", { unit: nameOf(top) })}</h3><p className="small soft">{say("keeps.all", { name: nameOf(top) })}</p>{phone ? inOne(all4(top)) : <div>{all4(top).map((one, n) => <div key={n}>{one}</div>)}</div>}</section>}
      {!able && <p className="unserved small soft">{t("manage.notAble")}{!anyone && places.some((p) => p.actions.includes("manage_grants")) && <> <button type="button" onClick={toNew}>{t("manage.notHereHow")}</button></>}</p>}
    </div>
  );
}

const NONE: never[] = [];
/** Parts places into those that say something of their own, with what they are in, and the rest, which is only what stands around it. One that was
    apart once stays so while this is open, so that nothing goes away under a hand. */
function useApart(all: { place: Place; depth: number }[], says: (place: Place) => boolean) {
  const [every, setEvery] = useState(false), seen = useRef(new Set<string>());
  const inside = new Map(all.map(({ place }) => [place.id, place]));
  for (const { place } of all) if (every || says(place)) for (let at: Place | undefined = place; at; at = inside.get(at.parent ?? "")) seen.current.add(at.id);
  // A line for one place alone would take the room of its row and say less.
  const left = all.filter(({ place }) => !seen.current.has(place.id));
  if (left.length === 1) seen.current.add(left[0]!.place.id);
  return { apart: all.filter(({ place }) => seen.current.has(place.id)), rest: left.length > 1 ? left.map(({ place }) => place) : NONE, show: () => setEvery(true) };
}

const SAID = ["talk", "speak", "look", "beneath", "shut", "mute", "blind"] as const;
const WAITS = { all: "manage.sum.waits", speak: "manage.sum.waits.speak", view: "manage.sum.waits.view" } as const;
/** With more places than this only the first is named. */
const NAMED = 6;
/** Where the names go in, for they are set apart: a room may be called "general". */
const GAP = "\u0000";
/** Of the places somebody was let in to, those where they are not, or where it is not known, are each one quiet line apart. */
const ELSEWHERE: { there: There; says: MessageKey; alone: MessageKey }[] = [{ there: "not_there", says: "manage.sum.also", alone: "manage.sum.would" }, { there: "unknown", says: "manage.sum.unsure", alone: "manage.sum.unsure" }];
const IN = { talk: "manage.sum.in.talk", speak: "manage.sum.in.speak", look: "manage.sum.in.look" } as const;
/** The rooms somebody is in with what they may do there, and what they are shut out of, in a sentence each. */
function Sum({ who, member, unit, places, stands }: { who: Who; member: Somebody | undefined; unit: Place; places: Place[]; stands: Stands }) {
  // The rooms come first, or "all of" would be read as said of each that follows.
  const there = places.filter((p) => !p.retired), each = [...there.filter((p) => p.kind === "room"), ...there.filter((p) => p.kind !== "room")].map((place) => {
    // What was given has no effect once it is denied for all around it, so nobody is said to be let in by it.
    const { all, own } = effective(stands, who, places, place);
    return { place, own, beneath: all.length > 0 && !own.length };
  });
  const some = (names: string[]) => (names.length > NAMED ? t("manage.andMore", { place: names.at(-1)!, count: names.length - 1 }) : listed(names));
  type Line = { key: string; waits: keyof typeof WAITS | null; says: string; at: string; quiet?: boolean };
  const inside = member ? spots(stands, member, places) : [], open = letIn(inside), called = (all: typeof inside) => some(all.map(({ place }) => (place.kind === "room" ? told(places, place) : nameOf(place))));
  const lines: Line[] = SAID.flatMap((is) => ([null, "speak", "view", "all"] as const).flatMap((waits): Line[] => {
    if (member && (is === "talk" || is === "speak" || is === "look")) {
      const there = open.filter((s) => s.there === "there" && s.is === is && pending(s.own) === waits);
      return there.length ? [{ key: `${is} ${waits}`, waits, says: t(IN[is], { places: GAP }), at: called(there) }] : [];
    }
    const at = each.filter(({ own, beneath }) => pending(own) === waits && (is === "beneath" ? beneath : given(own) === is || ((is === "mute" || is === "blind") && !!partly(own) && states(own, is === "mute" ? "speak" : "view", "deny"))));
    const names = at.map(({ place }) => (place.kind === "room" ? told(places, place) : t("manage.sum.all", { place: nameOf(place) })));
    return names.length ? [{ key: `${is} ${waits}`, waits, says: t(`manage.sum.${is}`, { places: GAP }), at: some(names) }] : [];
  }));
  // Somebody may be in a room without having been given anything there.
  const bare = inside.filter((s) => s.there === "there" && s.is === "none" && readable(s.place));
  if (bare.length) lines.push({ key: "bare", waits: null, says: t("manage.sum.bare", { places: GAP }), at: called(bare) });
  const keeps = who === "anyone" ? null : keptBy(stands, who, places, unit);
  if (keeps) lines.push({ key: "keeps", waits: null, says: t("manage.sum.keeps", { unit: GAP }), at: keeps });
  const known = inside.some((s) => s.there === "there");
  for (const { there, says, alone } of ELSEWHERE) {
    const at = open.filter((s) => s.there === there);
    if (at.length) lines.push({ key: there, waits: null, says: t(known ? says : alone, { places: GAP }), at: called(at), quiet: true });
  }
  // Where some of it is not theirs to read, it is not said that there is nothing.
  if (!lines.some(({ key }) => key !== "bare") && places.every((p) => readable(p) && !stands(who, p.id).length) && !bare.length) lines.push({ key: "none", waits: null, says: t("manage.sum.none"), at: "" });
  return lines.length > 0 && <div className="sum">{lines.map(({ key, waits, says, at, quiet }) => <p key={key} className={quiet ? "small soft" : undefined}>{says.split(GAP)[0]}{at && (quiet ? at : <b>{at}</b>)}{says.split(GAP)[1]}{waits && <span className="soft"> {t(WAITS[waits])}</span>}</p>)}</div>;
}

/** Where what stands comes from and since when, a deny before all else. */
export function since(own: Statement[], places: Place[]): string | null {
  const first = own.find((s) => s.effect === "deny") ?? own[0];
  if (!first) return null;
  const list = first.sources.find((s) => s.kind === "member_list");
  // Named only where it is another place's list, and one that the viewer manages.
  const from = places.find((p) => p.id === list?.resource && p.id !== first.resource);
  return t(list ? (from ? "manage.fromListOf" : "manage.fromList") : first.effect === "deny" ? "manage.sinceShut" : "manage.since", { when: clock(first.since), place: from ? nameOf(from) : "" });
}
/** The same in its place, and whether it is in force. */
function Since({ own, places }: { own: Statement[]; places: Place[] }) {
  const says = since(own, places);
  if (!says) return null;
  return (
    <>
      <span className="small soft">{says}</span>
      {pending(own) && <span className="small">{notYet(own)}</span>}
    </>
  );
}
