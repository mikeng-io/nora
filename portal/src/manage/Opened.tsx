import { SegmentedControl, Switch } from "glisse";
import { Ban, Eye, MessageCircle, Minus, type LucideIcon } from "lucide-react";
import { useRef, useState, type CSSProperties, type KeyboardEvent } from "react";
import { flushSync } from "react-dom";
import { readable, type Action, type Place, type Somebody, type Statement } from "../api/managed";
import { Brand } from "../gate/Brand";
import { listed, parts, t, type MessageKey } from "../i18n";
import { hue, nameOf as personOf, platformName } from "../shell/people";
import { useMe } from "../shell/session";
import { clock } from "../time";
import { above, ALLOWS, effective, given, inTree, LOOKS_AFTER, looksAfter, pending, seen, states, toChoose, toMake, type Choice, type Stands, type Who } from "./access";
import { around, called, GIVEN, nameOf, notYet, partly, told } from "./Board";
import { Changes } from "./Changes";
import { letIn, spots, type There } from "./there";
import { Sure, toNew, useManage, type Plan } from "./parts";

const KEEPS: Record<(typeof LOOKS_AFTER)[number], { name: MessageKey; note: MessageKey }> = {
  manage_members: { name: "manage.keeps.members", note: "manage.keeps.membersNote" },
  manage_grants: { name: "manage.keeps.grants", note: "manage.keeps.grantsNote" },
  delegate: { name: "manage.keeps.delegate", note: "manage.keeps.delegateNote" },
};
/** What is asked where a member list holds what is to end, by the one action that would be denied for it. */
const BLOCKS: Partial<Record<Action, MessageKey>> = { speak: "manage.sure.listed.speak", view: "manage.sure.listed.view", direct: "manage.sure.listed.direct" };
const OWN_BLOCKS: typeof BLOCKS = { speak: "manage.sure.own.listed.speak", view: "manage.sure.own.listed.view", direct: "manage.sure.own.listed.direct" };
const CHOICES: { value: Choice; Icon: LucideIcon; name: MessageKey }[] = [
  { value: "none", Icon: Minus, name: "manage.choice.none" }, { value: "look", Icon: Eye, name: "manage.choice.look" }, { value: "talk", Icon: MessageCircle, name: "manage.choice.talk" }, { value: "shut", Icon: Ban, name: "manage.given.shut" },
];
/** What is asked about, with what is said of it besides. `ends`: what it was asked from goes away once it is done. */
type Asked = { plan: Plan; ends: boolean; at: string; text: string | null; go: string | null; from: Element | null };

/** Moves along the choices and chooses none of them, for each changes what somebody may do. */
function along(e: KeyboardEvent<HTMLElement>) {
  const all = [...e.currentTarget.querySelectorAll<HTMLElement>("[role=radio]")], i = all.indexOf(e.target as HTMLElement);
  const to = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: -1 }[e.key];
  if (i < 0 || to === undefined) return;
  e.preventDefault();
  e.stopPropagation();
  all.at(to % all.length)!.focus();
}

/** One person, or anyone at all, opened in their row: what stands on each place, and what of it the one who asks may change. `able` is whether they have the proof that a change takes. */
export function Opened({ who, member, unit, places, stands, able }: { who: Who; member: Somebody | undefined; unit: Place; places: Place[]; stands: Stands; able: boolean }) {
  const { manage, busy, failure, still } = useManage();
  const [asked, setAsked] = useState<Asked | null>(null);
  const box = useRef<HTMLDivElement>(null), answer = useRef<HTMLDivElement>(null);
  const [last, setLast] = useState<string | null>(null);
  const me = useMe()?.person.id === who, anyone = who === "anyone", suspended = !!member?.suspended;
  const name = anyone ? t("manage.anyone") : member ? personOf(member) : "";
  const shut: MessageKey = me ? "manage.shutOwn" : "manage.shutHere";
  /** The places where Nora has begun a change that she finishes by herself. None is made there meanwhile, for she would not take it. */
  const [held, setHeld] = useState<ReadonlySet<string>>(new Set());
  const may = (place: Place, action: Place["actions"][number]) => able && !held.has(place.id) && place.actions.includes(action);
  /** What a change is chosen with. A press with the mouse need not take the keyboard along, so it is looked for by where it stands. */
  const control = (at: string) => {
    const there = [...box.current!.querySelectorAll<HTMLElement>("[data-at]")].find((e) => e.dataset.at === at), now = document.activeElement;
    return there?.contains(now) ? now : there?.querySelector("[role=switch], [role=radio][aria-checked=true]") ?? there?.querySelector("[role=radio]") ?? null;
  };
  const ask = (at: string, plan: Plan, text: string | null, go: string | null, ends = false, from = control(at)) => setAsked({ plan, ends, at, text, go, from });
  const does = async ({ at, plan, ends, from }: Asked) => {
    setLast(at);
    const end = await manage(plan);
    if (end === "last") return ask(at, { ...plan, confirmed: true }, t("manage.sure.own.last", { unit: nameOf(plan.place) }), t("manage.keeps.takeLast"), true, from);
    if (end && typeof end === "object") return ask(at, end, t("manage.sure.theirs", { name }), t("manage.keeps.give"), false, from);
    if (end === "finishing") flushSync(() => setHeld((was) => new Set(was).add(plan.place.id)));
    // The keyboard stays by what was said of it. What it was on goes with one's own right, or while Nora finishes.
    if (end === "done" && ends) box.current?.closest("tr")?.previousElementSibling?.querySelector("button")?.focus();
    else if (document.activeElement === document.body) (from instanceof HTMLElement && from.isConnected ? from : answer.current)?.focus();
  };
  /** Goes back to where it was asked from, for the question goes away with what was pressed in it. */
  const back = () => { if (asked?.from instanceof HTMLElement) asked.from.focus(); setAsked(null); };
  /** Ends what a member list holds only after that was said, for it takes a deny. */
  const blocked = (at: string, act: Plan, blocks: Action[]) => ask(at, act, t((blocks.length === 1 && (me ? OWN_BLOCKS : BLOCKS)[blocks[0]!]) || (me ? "manage.sure.own.listed" : "manage.sure.listed"), { name }), t(blocks.length === 1 ? "manage.blockHere" : shut));
  const sure = (at: string) => (
    <>
      {asked?.at === at && <Sure key={asked.plan.proofs ? "theirs" : String(asked.plan.confirmed)} plan={asked.plan} places={places} name={name} go={asked.go} busy={busy} onGo={(theirs) => { back(); void does(theirs ? { ...asked, plan: { ...asked.plan, theirs } } : asked); }} onLeave={back}>{asked.text}</Sure>}
      {last === at && <div ref={answer} tabIndex={-1}>{failure}</div>}
      {last === at && still && <p className="small" role="status">{still}</p>}
    </>
  );
  const choose = (place: Place, choice: Choice) => {
    const own = stands(who, place.id), revision = seen(own);
    // Anyone is let in to talk and to nothing else: to let them look is a choice of its own.
    if (anyone) return ask(place.id, { place, revision, ops: toMake(own, who, place.id, [["speak", choice === "talk" ? "allow" : "unset"]]).ops, wanted: choice === "talk" ? ["speak"] : [] }, choice === "talk" ? t("manage.sure.anyone") : null, t("manage.changeIt"));
    const { ops, blocks } = toChoose(own, who, place, choice), act: Plan = { place, revision, ops, wanted: ALLOWS[choice] };
    if (blocks.length) return blocked(place.id, act, blocks);
    // The list holds it and it is denied already, so there is nothing left to take back.
    if (!ops.length) return ask(place.id, act, t(me ? "manage.sure.own.stays" : "manage.sure.listed.stays", { name }), null);
    if (choice === "shut" && place.kind !== "room") return ask(place.id, act, t(me ? "manage.sure.own.out" : "manage.sure.out", { name, place: nameOf(place) }), t(shut));
    ask(place.id, act, me ? t("manage.sure.you") : null, t("manage.changeIt"));
  };
  const kept = (action: Action, place: Place, title: string, note: string) => {
    const own = stands(who, place.id).filter((s) => s.action === action), wide = above(places, place).map((by) => ({ by, own: stands(who, by.id).filter((s) => s.action === action) })).filter((w) => w.own.length);
    const all = [...own, ...wide.flatMap((w) => w.own)], on = !!states(all, action) && !states(all, action, "deny"), at = `${action}-${place.id}`;
    const keeps = LOOKS_AFTER.find((a) => a === action);
    // What stands on a place around this one is not changed here, and what is denied there cannot be given here.
    // Nobody gives themselves a management action, not even one that they gave up a moment ago.
    const others = !!keeps && me && !on;
    const fixed = suspended || others || wide.some((w) => states(w.own, action, "deny")) || (wide.length > 0 && !own.length) || !may(place, keeps ? "delegate" : "manage_grants");
    const turn = (to: boolean) => {
      if (busy) return;
      const { ops, blocks } = toMake(own, who, place.id, [[action, to ? "allow" : "unset"]]), act: Plan = { place, revision: seen(stands(who, place.id)), ops, wanted: to ? [action] : [] };
      if (blocks.length) return blocked(at, act, blocks);
      if (keeps && to) return ask(at, act, t(`manage.sure.${keeps}`, { name, unit: nameOf(place) }), t("manage.keeps.give"));
      if (anyone && to) return ask(at, act, t("manage.sure.shown", { place: nameOf(place) }), t("manage.showIt"));
      if (keeps && me) return ask(at, act, t("manage.sure.own", { unit: nameOf(place) }), t("manage.keeps.take"), true);
      ask(at, act, me ? t("manage.sure.you") : null, t("manage.changeIt"));
    };
    return (
      <div key={at} data-at={at}>
        <div className="kept">
          <div>
            <b id={`k-${at}`}>{title}</b>{note && <span className="small soft">{note}</span>}
            {others && able && <span className="small">{t("manage.keeps.byOthers")}</span>}
            <Since own={own} places={places} />
            {wide.map((w) => <span className="small soft" key={w.by.id}>{t("manage.over", { what: t(states(w.own, action, "deny") ? "manage.no" : "manage.yes"), place: nameOf(w.by) })}</span>)}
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
  const choosing = !suspended && all.some(({ place }) => may(place, "manage_grants"));
  return (
    <div className="person1 swap" ref={box} style={anyone ? undefined : ({ "--h": hue(who) } as CSSProperties)}>
      {!suspended && <Sum who={who} member={member} unit={unit} places={places} stands={stands} />}
      <div>
        <div className="key">
          <h3>{t("manage.where")}</h3>
          {choosing && <ul aria-hidden="true">{choices.map(({ value, Icon, name }) => <li key={value} data-choice={value}><Icon className="i" />{t(name)}</li>)}</ul>}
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
                    <div onKeyDownCapture={along}>
                      <SegmentedControl
                        aria-label={t("manage.givenAt", { name, place: nameOf(place) })} aria-busy={busy} data-stands={is}
                        value={value} onValueChange={(v) => { if (!busy && v !== value) choose(place, v as Choice); }} items={items}
                      />
                    </div>
                  ) : <span className={is === "shut" ? "st refused" : is === "none" ? "st soft" : "st"}>{t(is === "none" && (around(stands, who, places, place).length || too.length) ? "manage.given.here" : GIVEN[is])}</span>}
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
          {unit.primary && unit.actions.includes("manage_grants") && <section className="alone">{kept("direct", unit, t("manage.privately"), t(me ? "manage.privatelyOwn" : "manage.privatelyNote", { name }))}</section>}
          {(own || within.length > 0) && (
            <section>
              <h3>{t("manage.keeps", { unit: nameOf(unit) })}</h3>
              {member?.ready === false && <p className="small">{t(me ? "manage.keeps.notReadyOwn" : places.some((p) => looksAfter(stands, who, places, p)) ? "manage.keeps.notReadyAtHost" : "manage.keeps.notReady", { name })}</p>}
              {own && LOOKS_AFTER.map((action) => kept(action, unit, t(KEEPS[action].name), t(KEEPS[action].note)))}
              {within}
            </section>
          )}
          <Changes who={who} unit={unit} places={places} />
        </div>
      )}
      {!able && <p className="unserved small soft">{t("manage.notAble")}{!anyone && places.some((p) => p.actions.includes("manage_grants")) && <> <button type="button" onClick={toNew}>{t("manage.notHereHow")}</button></>}</p>}
    </div>
  );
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
  if (who !== "anyone" && looksAfter(stands, who, places, unit)) lines.push({ key: "keeps", waits: null, says: t("manage.sum.keeps", { unit: GAP }), at: nameOf(unit) });
  const known = inside.some((s) => s.there === "there");
  for (const { there, says, alone } of ELSEWHERE) {
    const at = open.filter((s) => s.there === there);
    if (at.length) lines.push({ key: there, waits: null, says: t(known ? says : alone, { places: GAP }), at: called(at), quiet: true });
  }
  // Where some of it is not theirs to read, it is not said that there is nothing.
  if (!lines.some(({ key }) => key !== "bare") && places.every((p) => readable(p) && !stands(who, p.id).length) && !bare.length) lines.push({ key: "none", waits: null, says: t("manage.sum.none"), at: "" });
  return lines.length > 0 && <div className="sum">{lines.map(({ key, waits, says, at, quiet }) => <p key={key} className={quiet ? "small soft" : undefined}>{says.split(GAP)[0]}{at && (quiet ? at : <b>{at}</b>)}{says.split(GAP)[1]}{waits && <span className="soft"> {t(WAITS[waits])}</span>}</p>)}</div>;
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
      <span className="small soft">{t(list ? (from ? "manage.fromListOf" : "manage.fromList") : first.effect === "deny" ? "manage.sinceShut" : "manage.since", { when: clock(first.since), place: from ? nameOf(from) : "" })}</span>
      {pending(own) && <span className="small">{notYet(own)}</span>}
    </>
  );
}
