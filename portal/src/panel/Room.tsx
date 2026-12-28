import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { cn } from "cn";
import { ArrowLeft, Check, Plus, UsersRound } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode, type RefObject } from "react";
import { Button, buttonVariants } from "@portal/ui/button";
import { Checkbox } from "@portal/ui/checkbox";
import { Input } from "@portal/ui/input";
import { RadioGroup, RadioGroupItem } from "@portal/ui/radio-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@portal/ui/select";
import { Switch } from "@portal/ui/switch";
import { isHere, managesRooms, readable, type Place } from "../api/managed";
import type { ResourceSettings } from "../api/panel";
import { q } from "../api/queries";
import { Brand } from "../gate/Brand";
import { t } from "../i18n";
import { above, inTree } from "../manage/access";
import { nameOf } from "../manage/Board";
import { Words } from "../manage/parts";
import { RoomPeople } from "../manage/RoomPeople";
import { useOnlyHere } from "../shell/onlyHere";
import { nameOf as nameOfPerson, platformName } from "../shell/people";
import { onPhone } from "../shell/phone";
import { Held } from "../threads/ReadNotice";
import { clock } from "../time";
import { settle } from "../you/keyboard";
import { Below } from "./Below";
import { Line, Lines } from "./Line";
import { useOver } from "./over";
import { Facts, Head } from "./parts";
import { addressOfPlace, Besides, changes, useRegistry, whyNot } from "./registry";
import { hears, StandsThere, tellsWhere, toolNames } from "./Rooms";
import { Act, Sure } from "./Sure";
import { Title } from "./title";
import { p, type Word } from "./words";
import { useCameFrom } from "./view";

/** How often it is looked whether somebody gave the sign that one waits for, in ms. */
const LOOKS_MS = 10_000;
export const BackToRooms = () => <Link to={"/panel/rooms" as never} search={useCameFrom("/panel/rooms") as never} className="cp-back-to"><ArrowLeft className="i" aria-hidden="true" />{p("page.rooms")}</Link>;

/** One group, server or room at its own address: how it is set, who is there, and whatever can be done with it. */
export function RoomPage({ id }: { id: string }) {
  const read = useQuery({ ...q.places, refetchInterval: ({ state }) => ((state.data?.payload?.items as Place[] | undefined)?.some((x) => x.id === id && x.waiting) ? LOOKS_MS : false) }), places = read.data?.payload?.items ?? [], place = places.find((x) => x.id === id && x.kind !== "instance");
  if (place) return <One key={id} place={place} places={places} />;
  return <><BackToRooms /><Head title={p("page.rooms")} /><Held read={read} what={t("read.managed")} many={3}>{() => <p className="soft">{p("rooms.unknown")}</p>}</Held></>;
}

/** The group that something is in, as far as that is told. */
const unitOf = (places: Place[], place: Place) => [place, ...above(places, place)].find((x) => x.kind === "unit") ?? place;
const kindOf = ({ kind, platform }: Place) => (kind === "unit" ? p("rooms.kind.unit") : p(`rooms.kind.${kind as "room"}`, { platform: platformName(platform ?? "") }));

function One({ place, places }: { place: Place; places: Place[] }) {
  const { kind, waiting, removed, retired, settings, origin } = place, name = nameOf(place), unit = unitOf(places, place), server = places.find((x) => x.id === place.parent && x.kind === "space"), can = changes(place), inside = places.filter((x) => x.parent === place.id && x.kind !== "unit" && !x.removed);
  const mine = [...above(places, unit), unit, ...inTree(places, unit.id).map((x) => x.place)].filter(isHere);
  // What was pressed may be gone once it is done. The keyboard then goes on where that stood.
  const phone = onPhone.use(), main = useRef<HTMLDivElement>(null), did = useRef(false), stands = `${!!waiting} ${!!removed} ${place.parent}`;
  useEffect(() => { if (did.current) settle(main.current); did.current = false; }, [stands]);
  const facts: [string, ReactNode][] = [
    [p("rooms.in"), kind !== "unit" && <Link to={addressOfPlace(unit.id) as never}>{nameOf(unit)}</Link>], [p("rooms.server"), server && <Link to={addressOfPlace(server.id) as never}>{nameOf(server)}</Link>],
    // Who added one and on which day is not told of one that she already takes part in, so of that nothing is said.
    [p("rooms.came"), kind !== "unit" && (origin === "discovered" ? p("rooms.came.discovered") : !can && p("rooms.came.file"))],
  ];
  return (
    <>
      <BackToRooms />
      <div className="cp-top"><span className="tile">{kind === "unit" ? <UsersRound className="i" aria-hidden="true" /> : <Brand of={place.platform ?? ""} />}</span><div><Title>{name}</Title><p className="soft">{kindOf(place)}</p></div>{(kind !== "unit" || removed) && <StandsThere place={place} />}</div>
      {kind === "room" && settings && !waiting && !removed && !retired && <p className="cp-room-is">{p(settings.home_room && settings.proactive ? (settings.ambient ? "rooms.she.allUnasked" : "rooms.she.addressedUnasked") : settings.ambient ? "rooms.she.all" : "rooms.she.addressed")}</p>}
      <div className="cp-one-way">
        <div ref={main} tabIndex={-1}>
          {waiting && <Waits place={place} waiting={waiting} unit={unit} />}
          {retired && !removed && <p className="note"><span>{t("manage.retiredNote")}</span></p>}
          {place.primary && <p className="soft">{p("rooms.primary")}</p>}
          {!waiting && !retired && (can ? <SetHow key={place.id} place={place} places={places} unit={unit} server={server} /> : settings && <section className="blk"><h2>{p("rooms.how.title")}</h2><Told place={place} places={places} /></section>)}
          {!can && <p className="small soft">{whyNot(place)}</p>}
          {kind !== "room" && isHere(place) && <section className="blk">
            <div className="cp-lead"><h2>{p("rooms.all")}</h2>{kind === "unit" && can && <Link to={"/panel/rooms/new" as never} search={{ group: place.id } as never} data-slot="button" className={cn(buttonVariants({ variant: "outline" }))}><Plus aria-hidden="true" />{p("rooms.add")}</Link>}</div>
            {inside.length && phone ? <Lines>{inside.map((x) => <li key={x.id}><Line to={addressOfPlace(x.id)} media={<Brand of={x.platform ?? ""} />} name={nameOf(x)} says={kindOf(x)} value={(x.retired || x.waiting) && <StandsThere place={x} />} /></li>)}</Lines> : inside.length ? <ul className="cp-rest">{inside.map((x) => <li key={x.id}><span className="tile"><Brand of={x.platform ?? ""} /></span><span><Link to={addressOfPlace(x.id) as never} className="cp-over">{nameOf(x)}</Link><span className="small soft">{kindOf(x)}</span></span>{(x.retired || x.waiting) && <StandsThere place={x} />}</li>)}</ul> : <p className="soft">{p("rooms.none")}</p>}
          </section>}
          {kind === "room" && isHere(place) && !retired && mine.some(readable) && <div className="blk"><RoomPeople room={place} unit={unit} places={mine} /></div>}
          {can && <Does place={place} places={places} unit={unit} inServer={!!server} onDo={() => { did.current = true; }} main={main} />}
        </div>
        {facts.some(([, is]) => is) && <aside><h2>{p("con.now")}</h2><Facts all={facts} /></aside>}
      </div>
    </>
  );
}

/** What one waits for: that somebody inside says that she belongs there, or that its member list shows who added it. */
function Waits({ place: { kind, platform }, waiting: { since, by, member_list: list }, unit }: { place: Place; waiting: NonNullable<Place["waiting"]>; unit: Place }) {
  const on = platformName(platform ?? ""), says = kind === "room" && !!unit.words_inside;
  return (
    <section className="cp-give">
      <h2>{p("rooms.waitsTitle")}</h2>
      <p>{p("rooms.waitsBy", { name: nameOfPerson(by), when: clock(since) })}</p>
      {/* A server is known by its member list alone, for no word in one of its channels is about all of it. */}
      {says ? <ol><li>{p("rooms.waitsIn", { platform: on })}</li><li>{p("rooms.waitsSay")}<InRoom unit={unit} /></li></ol> : <p>{p("rooms.waitsIn", { platform: on })}</p>}
      {list ? <p className={says ? "small soft" : undefined}>{p(says ? "rooms.waitsList" : "rooms.waitsListAlone", { platform: on })}</p> : kind === "room" && !says && <p className="note"><span>{p("rooms.waitsUnheard")}</span></p>}
    </section>
  );
}
/** What is said in a room so that she takes part there. */
export const InRoom = ({ unit }: { unit: Place }) => <div className="cp-say"><Words>{`@nora !!! register this room to the ${nameOf(unit)} group`}</Words></div>;

/** How a room is set, where nothing of it can be changed here. */
const Told = ({ place, places }: { place: Place; places: Place[] }) => {
  const { ambient, location_disclosure: tells, home_room: home, proactive, voice, tools, purpose } = place.settings!;
  return <Facts all={[[p("rooms.set.purpose"), purpose], [p("rooms.set.ambient"), hears(ambient)], [p("rooms.set.where"), tellsWhere(tells)], [p("rooms.set.unasked"), t(home && proactive ? "manage.yes" : "manage.no")], [p("rooms.set.voice"), voice && t("manage.yes")], [p("rooms.set.tools"), toolNames(tools, places.find((x) => x.kind === "instance")?.tool_servers)]]} />;
};

type Of = { place: Place; places: Place[]; unit: Place };
/** What each thing is called that is set on one. */
const CALLED: { [K in keyof ResourceSettings]: Word } = { name: "rooms.set.name", purpose: "rooms.set.purpose", ambient: "rooms.set.ambient", location_disclosure: "rooms.set.where", tools: "rooms.set.tools", proactive: "rooms.set.unasked", voice: "rooms.set.voice", takes_new_channels: "rooms.set.takes" }, KEYS = Object.keys(CALLED) as (keyof ResourceSettings)[];
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
/** How it is set as a form: what was changed is saved together, and before that it is said what follows. */
function SetHow({ place, places, unit, server }: Of & { server: Place | undefined }) {
  const { kind, settings, server: shared, own = [], label = null, platform } = place, uid = useId(), instance = places.find((x) => x.kind === "instance"), all = instance?.tool_servers ?? [], mayAll = managesRooms(instance), above = places.find((x) => x.id === place.parent), mayOne = managesRooms(above) || managesRooms(place) && !above;
  const has = shared ?? settings, inherits = (what: "ambient" | "location_disclosure" | "tools") => !!server && !own?.includes(what);
  const base: ResourceSettings = kind === "unit" ? { name: label } : { name: label, ...(settings && { purpose: settings.purpose ?? null, proactive: settings.home_room && settings.proactive, voice: settings.voice }), ...(shared && { takes_new_channels: shared.takes_new_channels }), ...(has && { ambient: inherits("ambient") ? null : has.ambient, location_disclosure: inherits("location_disclosure") ? null : has.location_disclosure, tools: inherits("tools") ? null : has.tools }) };
  // What is meant, with how it stood when that was begun. What stands otherwise by now is somebody else's doing, and is told before it is saved over.
  const [meant, setMeant] = useState<{ set: ResourceSettings; seen: string; was: ResourceSettings } | null>(null), [saved, setSaved] = useState(false), { ask, busy, noted, says, forget } = useRegistry(true), form = useRef<HTMLFormElement>(null);
  /** On a phone each of them is a row, and is changed by itself over the page. `last` is the one that was saved. */
  const phone = onPhone.use(), sheet = useOver({ held: busy, drop: () => { if (meant) { forget(); setMeant(null); } } }), [last, setLast] = useState<string>();
  const draft = meant?.set ?? {}, now = { ...base, ...draft }, open = !!meant, meanwhile = !!meant && meant.seen !== place.revision, theirs = meanwhile ? KEYS.filter((key) => key in draft && !same(base[key], meant.was[key])) : [];
  useOnlyHere(open);
  // Somebody else set all of it just so, or an answer that never came was a yes: there is nothing left to save.
  if (meanwhile && !busy && KEYS.every((key) => !(key in draft) || same(draft[key], base[key]))) setMeant(null);
  const put = <K extends keyof ResourceSettings>(key: K, to: ResourceSettings[K]) => {
    forget();
    setSaved(false);
    setMeant((before) => {
      const { [key]: _, ...rest } = before?.set ?? {}, set = same(to, base[key]) ? rest : { ...rest, [key]: to };
      return Object.keys(set).length ? { set, seen: before?.seen ?? place.revision!, was: before?.was ?? base } : null;
    });
  };
  const leave = () => { if (phone) return sheet.close(); forget(); setMeant(null); settle(form.current); };
  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (!open || busy) return;
    const { proactive, name, purpose, ...rest } = draft, set: ResourceSettings = { ...rest, ...(name !== undefined && { name: name?.trim() || null }), ...(purpose !== undefined && { purpose: purpose?.trim() || null }), ...(proactive !== undefined && { proactive, ...(proactive && !settings?.home_room && { home_room: true }) }) };
    if ((await ask({ kind: "change_resource", subject: place.id, revision: place.revision!, set }))?.outcome.match(/^(complete|incomplete)$/)) { setMeant(null); setSaved(true); setLast(sheet.open); if (phone) sheet.done(); else settle(form.current); }
  };
  const within = inTree(places, unit.id).map((x) => x.place).filter((x) => x.id !== place.id && !x.retired), home = within.find((x) => x.settings?.home_room && x.settings.proactive), heard = within.find((x) => x.parent === place.parent && x.settings?.voice);
  const follows = [
    // What a room takes from its server again is as much a change as what is chosen for it.
    draft.ambient && p(kind === "space" ? "rooms.will.allServer" : "rooms.will.all"), draft.ambient === null && serverHas(server)?.ambient && p("rooms.will.all"), (draft.location_disclosure || (draft.location_disclosure === null && serverHas(server)?.location_disclosure)) && p("rooms.will.where"),
    draft.proactive && home && p("rooms.will.unasked", { room: nameOf(home) }), draft.voice && heard && p("rooms.will.voice", { room: nameOf(heard) }), draft.takes_new_channels !== undefined && p(draft.takes_new_channels ? "rooms.will.takes" : "rooms.will.takesNot"),
  ].filter((line): line is string => !!line);
  /** What holds, with what comes from the server. */
  const holds: ResourceSettings = { ...base, ...(has && { ambient: has.ambient, location_disclosure: has.location_disclosure, tools: has.tools }) };
  const keys = { onSubmit: (e: FormEvent) => void save(e), onKeyDown: (e: KeyboardEvent) => { if (e.key === "Escape" && open && (e.target as Element).getAttribute("aria-expanded") !== "true") leave(); } };
  /** `flag`: whether it is turned by a switch, which its row on a phone has too. */
  const row = (key: string, of: keyof ResourceSettings, name: string, about: string, control: (says: { "aria-labelledby": string; "aria-describedby": string }) => ReactNode, flag?: (says: object) => ReactNode) => phone ? (
    <li key={key}>
      <Line name={name} onOpen={() => sheet.to(key)} value={!flag && (of === "name" && !label ? place.name : tells(of, holds))} says={<><span role="status" className="cp-said">{saved && !open && last === key && <span className="st sent"><Check aria-hidden="true" />{p("do.saved")}</span>}</span>{(of === "ambient" || of === "location_disclosure" || of === "tools") && inherits(of) && p("rooms.set.asServer")}</>}>{flag?.({ "aria-label": name })}</Line>
      {saved && !open && last === key && says}
      <Below id={key} title={<span id={`${uid}-${key}`}>{name}</span>} sheet={sheet}>
        <form className="cp-change-it" {...keys}>
          <p className="soft" id={`${uid}-${key}-does`}>{about}</p>
          {control({ "aria-labelledby": `${uid}-${key}`, "aria-describedby": `${uid}-${key}-does` })}
          {open ? <div className="cp-ask swap">
            {meanwhile && <p role="status"><b>{p(theirs.length ? "rooms.meanwhile" : "rooms.meanwhileElse")}</b> {theirs.map((key) => p("rooms.meanwhileNow", { what: p(key === "name" && kind === "unit" ? "rooms.set.unitName" : CALLED[key]!), now: tells(key, base) })).join(" ")}</p>}
            {follows.length > 0 && <p role="status">{follows.join(t("join.sentences"))}</p>}
            {says}
            {!noted && <div><Button type="submit" size="sm" disabled={busy}>{p(meanwhile ? "set.allTheSame" : "do.save")}</Button><Button type="button" variant="ghost" size="sm" disabled={busy} onClick={leave}>{p("do.leave")}</Button></div>}
          </div> : null}
        </form>
      </Below>
    </li>
  ) : <li key={key}><div className="cp-line"><div className="cp-does"><b id={`${uid}-${key}`}>{name}</b><span className="small soft" id={`${uid}-${key}-does`}>{about}</span></div><div className="cp-holds">{control({ "aria-labelledby": `${uid}-${key}`, "aria-describedby": `${uid}-${key}-does` })}</div></div></li>;
  const chooses = (key: "ambient" | "location_disclosure", word: (yes: boolean) => string, may: boolean) => (s: object) => {
    const value = now[key], items = [...(server ? [{ value: "server", label: p("rooms.set.server", { value: word(!!serverHas(server)?.[key]) }) }] : []), { value: "yes", label: word(true) }, { value: "no", label: word(false) }];
    if (!may) return <><strong>{word(!!has?.[key])}</strong><span className="small soft">{p("rooms.set.instance")}</span></>;
    if (phone) return <RadioGroup {...s} className="cp-any" readOnly={busy} value={value === null ? "server" : value ? "yes" : "no"} onValueChange={(to) => put(key, to === "server" ? null : to === "yes")}>{items.map((i) => <label key={i.value} className="cp-way-of"><RadioGroupItem value={i.value} /><span>{i.label}</span></label>)}</RadioGroup>;
    return <Select items={items} readOnly={busy} value={value === null ? "server" : value ? "yes" : "no"} onValueChange={(to) => put(key, to === "server" ? null : to === "yes")}><SelectTrigger {...s}><SelectValue /></SelectTrigger><SelectContent>{items.map((i) => <SelectItem key={i.value} value={i.value}>{i.label}</SelectItem>)}</SelectContent></Select>;
  };
  /** The switch in a row says what holds, never what is meant. */
  const turned = (key: "proactive" | "voice" | "takes_new_channels", may: boolean, row: string) => phone && may ? (s: object) => <Switch nativeButton render={<button type="button" />} {...s} readOnly={busy} checked={!!holds[key]} onCheckedChange={(on) => { put(key, on); sheet.to(row); }} /> : undefined;
  const turns = (key: "proactive" | "voice" | "takes_new_channels", may: boolean) => (s: object) => (may && phone ? <label className="cp-way-of cp-turn"><span>{t(now[key] ? "manage.yes" : "manage.no")}</span><Switch nativeButton render={<button type="button" />} {...s} readOnly={busy} checked={!!now[key]} onCheckedChange={(on) => put(key, on)} /></label> : may ? <Switch nativeButton render={<button type="button" />} {...s} readOnly={busy} checked={!!now[key]} onCheckedChange={(on) => put(key, on)} /> : <><strong>{t(now[key] ? "manage.yes" : "manage.no")}</strong><span className="small soft">{p("rooms.set.outside", { place: above ? nameOf(above) : nameOf(unit) })}</span></>);
  const writes = (key: "name" | "purpose", max: number, hint?: string) => (s: object) => <Input className="cp-text" {...s} readOnly={busy} autoComplete="off" maxLength={max} placeholder={hint} value={now[key] ?? ""} onChange={(e) => put(key, e.target.value === "" ? null : e.target.value)} />;
  const tells = (key: keyof ResourceSettings, is: ResourceSettings) => {
    const as = (word: (of: NonNullable<Place["server"]> | ResourceSettings) => string) => (is[key] === null ? p("rooms.set.server", { value: word(serverHas(server)!) }) : word(is));
    if (key === "ambient") return as((of) => hears(!!of.ambient));
    if (key === "location_disclosure") return as((of) => tellsWhere(!!of.location_disclosure));
    if (key === "tools") return as((of) => toolNames(of.tools ?? [], all));
    return key === "name" || key === "purpose" ? (is[key] ?? p("set.nothing")) : t(is[key] ? "manage.yes" : "manage.no");
  };
  const rows = (
    <>
      {kind === "unit" ? row("name", "name", p("rooms.set.unitName"), p("rooms.set.unitNameNote"), writes("name", 100)) : row("name", "name", p("rooms.set.name"), p("rooms.set.nameNote", { platform: platformName(platform ?? "") }), writes("name", 100, place.name ?? undefined))}
      {settings && row("purpose", "purpose", p("rooms.set.purpose"), p("rooms.set.purposeNote"), writes("purpose", 200))}
      {has && row("ambient", "ambient", p("rooms.set.ambient"), p("rooms.set.ambientNote"), chooses("ambient", hears, true))}
      {has && row("where", "location_disclosure", p("rooms.set.where"), p("rooms.set.whereNote"), chooses("location_disclosure", tellsWhere, mayAll))}
      {settings && row("unasked", "proactive", p("rooms.set.unasked"), home && !(settings.home_room && settings.proactive) ? p("rooms.set.unaskedNow", { room: nameOf(home) }) : p("rooms.set.unaskedNote"), turns("proactive", mayOne || settings.home_room), turned("proactive", mayOne || settings.home_room, "unasked"))}
      {settings && server && row("voice", "voice", p("rooms.set.voice"), heard && !settings.voice ? p("rooms.set.voiceNow", { room: nameOf(heard) }) : p("rooms.set.voiceNote"), turns("voice", mayOne), turned("voice", mayOne, "voice"))}
      {shared && row("takes", "takes_new_channels", p("rooms.set.takes"), p("rooms.set.takesNote"), turns("takes_new_channels", true), turned("takes_new_channels", true, "takes"))}
      {has && row("tools", "tools", p("rooms.set.tools"), p("rooms.set.toolsNote"), (s) => (!mayAll ? <><strong>{toolNames(has.tools, all)}</strong><span className="small soft">{p("rooms.set.instance")}</span></> : (
        <div className="cp-tools" role="group" {...s}>
          {server && <label><Checkbox readOnly={busy} checked={now.tools !== null} onCheckedChange={(on) => put("tools", on ? (serverHas(server)?.tools ?? []) : null)} /><span>{p("rooms.set.ownTools")}</span></label>}
          {now.tools ? all.map((tool) => <label key={tool.id}><Checkbox readOnly={busy} checked={now.tools!.includes(tool.id)} onCheckedChange={(on) => put("tools", on ? [...now.tools!, tool.id].sort() : now.tools!.filter((x) => x !== tool.id))} /><span>{tool.name}</span></label>) : <span className="small soft">{p("rooms.set.server", { value: toolNames(serverHas(server)?.tools ?? [], all) })}</span>}
        </div>
      )))}
    </>
  );
  if (phone) return <Lines title={kind !== "unit" && p("rooms.how.title")} note={kind === "space" && p("rooms.how.serverNote")}>{rows}</Lines>;
  return (
    <form ref={form} tabIndex={-1} className="blk cp-how-set" {...keys}>
      {kind !== "unit" && <h2>{p("rooms.how.title")}</h2>}
      {kind === "space" && <p className="small soft">{p("rooms.how.serverNote")}</p>}
      <ul className="cp-sets">{rows}</ul>
      {open && (
        <div className="cp-ask cp-saves swap">
          {meanwhile && <div role="status"><b>{p(theirs.length ? "rooms.meanwhile" : "rooms.meanwhileElse")}</b>{theirs.length > 0 && <ul className="cp-also">{theirs.map((key) => <li key={key}>{p("rooms.meanwhileNow", { what: p(key === "name" && kind === "unit" ? "rooms.set.unitName" : CALLED[key]!), now: tells(key, base) })}</li>)}</ul>}</div>}
          <div role="status"><b>{p("rooms.will")}</b>{follows.length > 0 && <ul className="cp-also">{follows.map((line) => <li key={line}>{line}</li>)}</ul>}</div>
          {says}
          {!noted && <div><Button type="submit" size="sm" disabled={busy}>{p(meanwhile ? "set.allTheSame" : "do.save")}</Button><Button type="button" variant="ghost" size="sm" onClick={leave}>{p("do.leave")}</Button></div>}
        </div>
      )}
      <p role="status" className="small cp-saved">{saved && !open && <><span className="st sent"><Check aria-hidden="true" />{p("do.saved")}</span>{says}</>}</p>
    </form>
  );
}
const serverHas = (server: Place | undefined) => server?.server;

/** What can be done with one: another group, away, or back. */
function Does({ place, places, unit, inServer, onDo, main }: Of & { inServer: boolean; onDo: () => void; main: RefObject<HTMLElement | null> }) {
  const { id, kind, revision, removed, waiting, primary, retired } = place, name = nameOf(place), top = places.find((x) => x.kind === "instance"), mayAll = managesRooms(top), registry = useRegistry(), { ask, busy, says, mean } = registry;
  const [to, setTo] = useState<string | null>(null), [doing, setDoing] = useState<"move" | "remove" | "back">("move"), of = kind as "room" | "space" | "unit";
  const units = places.filter((x) => x.kind === "unit" && x.id !== unit.id && isHere(x)).map((x) => ({ value: x.id, label: nameOf(x) })), target = places.find((x) => x.id === to);
  const go = (what: typeof doing, asked: Parameters<typeof ask>[0]) => { setDoing(what); onDo(); void ask(asked); };
  const full = kind === "unit" && places.some((x) => x.parent === id && !x.removed), moves = !removed && !waiting && !retired && kind !== "unit" && !inServer && mayAll && units.length > 0, takes = !removed && !primary && (kind !== "unit" || mayAll) && (!retired || removed);
  if (!moves && !takes && !removed) return null;
  return (
    <section className="blk">
      <ul className="cp-acts">
        {moves && <Act name={p("rooms.do.move")} note={p("rooms.do.moveNote")}><form className="cp-to-unit" onSubmit={(e) => { e.preventDefault(); if (to) go("move", { kind: "move_resource", subject: id, unit: to, revision: revision! }); }}>
          <Select items={units} value={to} onValueChange={setTo}><SelectTrigger aria-label={p("rooms.do.moveTo")}><SelectValue placeholder={p("rooms.do.moveTo")} /></SelectTrigger><SelectContent>{units.map((u) => <SelectItem key={u.value} value={u.value}>{u.label}</SelectItem>)}</SelectContent></Select>
          <Button type="submit" variant="outline" disabled={busy || !to}>{p("rooms.do.moveGo")}</Button>
        </form></Act>}
        {takes && (waiting ? <Act name={p("rooms.do.cancelWait")} note={p("rooms.do.cancelWaitNote")}><Button variant="outline" disabled={busy} onClick={() => go("remove", { kind: "remove_resource", subject: id, revision: revision! })}>{p("con.stop")}</Button></Act>
          : <Act name={p("rooms.do.remove")} note={p(`rooms.do.removeNote.${of}`)}>{!full && <Sure bad name={p("rooms.do.removeGo")} busy={busy} title={p("rooms.sure.remove", { name })} go={p("rooms.do.removeGo")} onSure={() => go("remove", { kind: "remove_resource", subject: id, revision: revision! })} all={[[p("rooms.sure.stops"), p(`rooms.sure.stops.${of}`)], [p("rooms.sure.stays"), kind !== "unit" && p("rooms.sure.stays.room")], [p("rooms.sure.again"), p("rooms.sure.back.room")]]} />}</Act>)}
        {removed && (kind === "room" || mayAll) && <Act name={p("rooms.do.back")} note={p(`rooms.do.backNote.${of}`)}><Button disabled={busy} onClick={() => go("back", { kind: "restore_resource", subject: id, revision: revision! })}>{p("rooms.do.backGo")}</Button></Act>}
      </ul>
      {says}
      <Besides of={registry} bad={doing === "remove"} title={p(doing === "move" ? "rooms.sure.move" : doing === "remove" ? "rooms.sure.remove" : "rooms.sure.back", { name, unit: target ? nameOf(target) : "" })} go={p(doing === "move" ? "rooms.do.moveGo" : doing === "remove" ? "rooms.do.removeGo" : "rooms.do.backGo")} unit={doing === "move" && target ? target : unit} was={unit} to={main} onGo={() => { onDo(); void mean(); }} />
    </section>
  );
}
