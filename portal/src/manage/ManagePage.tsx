import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { cn } from "cn";
import { KeyRound, Plus, Search, Slash, X } from "lucide-react";
import { lazy, Suspense, useDeferredValue, useEffect, useMemo, useState } from "react";
import { isHere, readable, type Place } from "../api/managed";
import { q } from "../api/queries";
import { listed, t, tn } from "../i18n";
import { Head } from "../panel/parts";
import { PanelLink, panelLink } from "../panel/link";
import { Person, Persons } from "../panel/Persons";
import { p as say } from "../panel/words";
import { useNames } from "../shell/people";
import { onPhone } from "../shell/phone";
import { Nothing, Waiting } from "../shell/states";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { Button, buttonVariants } from "@portal/ui/button";
import { InputGroup, InputGroupAddon, InputGroupInput } from "@portal/ui/input-group";
import { ToggleGroup, ToggleGroupItem } from "@portal/ui/toggle-group";
import { above, allows, denied, given, inTree, looksAfter, type Who } from "./access";
import { Board, held, nameOf } from "./Board";
import { chosen as kept } from "./chosen";
import { Opened } from "./Opened";
import { ADD, REGISTER, REMOVE, ToSay } from "./parts";
import { useKeepers, useReach } from "./reach";
import { changes } from "../panel/registry";
import { Rooms } from "../panel/Rooms";

/** With more people than this there is a box to find one, and so many more are drawn at a time. */
const MANY = 12, PAGE = 50;
/** Names of two units that are longer than this together do not fit beside each other. */
const BESIDE = 24;
const NONE: never[] = [];
const UnitList = lazy(() => import("./UnitList").then((m) => ({ default: m.UnitList })));

/** Whose row is open, where the page's address says it. */
type Shown = { who?: Who | undefined; onWho?: (who: Who | null) => void };
/** Which group is looked at, where the page's address says it. */
type In = { group?: string | undefined; onGroup?: (group: string) => void };

/** Two pages of the control panel, for those who look after a unit: what was given to whom in it, and its rooms. */
export function ManagePage({ view, group, onGroup, ...opened }: { view: "people" | "rooms" } & Shown & In) {
  const managed = useQuery(q.places);
  const chosen = kept.use();
  const places = managed.data?.payload?.items ?? NONE;
  // Somebody may look after a server or a room alone; then that is the top of what they see.
  const tops = places.filter((p) => isHere(p) && (p.kind === "unit" || (p.parent === null && p.kind !== "instance")));
  /** This Nora herself, for whoever looks after something of the whole of it: then it is only that there is no group yet. */
  const whole = places.find((p) => p.kind === "instance" && p.actions.length > 0);
  const asked = tops.find((u) => u.id === group), top = asked ?? tops.find((u) => u.id === chosen?.id) ?? tops[0];
  // What an address asks for is what is looked at from then on, on the other page as well.
  useEffect(() => { if (asked) kept.set(asked); }, [asked]);
  // What they looked after a moment ago and do not any more is said, and not only gone.
  const [lost, setLost] = useState<Place | null>(null), gone = managed.isSuccess && chosen && !tops.some((u) => u.id === chosen.id) ? chosen : null;
  // It is said once: what is looked at instead is what was chosen from now on.
  useEffect(() => { if (gone) { setLost(gone); kept.set(top ?? null); } else if (!chosen && top) kept.set(top); }, [chosen, top, gone]);
  // What lies above it, as far as it is theirs too, says something about it and is shown beside it.
  const mine = useMemo(() => (top ? [...above(places, top), top, ...inTree(places, top.id).map(({ place }) => place)] : NONE), [places, top]);
  // What she takes no part in yet, or any more, has nobody in it.
  const here = useMemo(() => mine.filter(isHere), [mine]);
  // On a phone somebody who was opened has the page to themselves.
  const alone = onPhone.use() && view === "people" && !!opened.who && !!top;
  return (
    <>
      {!alone && <div className="top">
        <div>
          <h1>{say(`page.${view}`)}</h1>
          {top ? <KeptBy key={top.id} unit={top} places={here} /> : <p className="soft">{whole && view === "rooms" ? say("lede.rooms") : t("manage.lede")}</p>}
        </div>
        {tops.length > 1 && <Tops tops={tops} value={top!.id} onChoose={(id) => { kept.set(tops.find((u) => u.id === id)!); onGroup?.(id); }} />}
      </div>}
      {lost && <p className="note" role="status">{t("manage.lost", { place: nameOf(lost) })}</p>}
      <Held read={managed} what={t("read.managed")} many={5} none={t("manage.nothing")}>{() => (!top ? (whole ? <div className="cp-empty"><p>{say(view === "rooms" ? "rooms.noGroup" : "people.noGroup")}</p>{changes(whole) && <PanelLink to={panelLink("rooms", "new-group")} data-slot="button" className={cn(buttonVariants({ variant: "outline" }))}><Plus aria-hidden="true" />{say("rooms.addGroup")}</PanelLink>}</div> : <Nothing>{t("manage.nothing")}</Nothing>) : view === "rooms" ? <Rooms key={top.id} unit={top} places={mine} every={places} /> : <People key={top.id} unit={top} places={here} {...opened} />)}</Held>
      {!top && !whole && managed.isSuccess && <p><Link to="/you" data-slot="button" className={cn(buttonVariants({ variant: "outline" }))}>{t("manage.toYou")}</Link></p>}
    </>
  );
}

function Tops({ tops, value, onChoose }: { tops: Place[]; value: string; onChoose: (id: string) => void }) {
  const items = tops.map((u) => ({ value: u.id, label: u.name ?? t("room.unnamed") })), says = t("manage.unit");
  // Pressing the chosen one again chooses nothing, for one of them is always looked at.
  if (items.length === 2 && items.map((i) => i.label).join("").length <= BESIDE) return <ToggleGroup aria-label={says} value={[value]} onValueChange={([to]) => { if (to) onChoose(to); }}>{items.map((i) => <ToggleGroupItem key={i.value} value={i.value} tabIndex={i.value === value ? 0 : -1}>{i.label}</ToggleGroupItem>)}</ToggleGroup>;
  // Until its code is there the name stands where the list will.
  return <Suspense fallback={<Button variant="outline" disabled>{items.find((i) => i.value === value)?.label}</Button>}><UnitList says={says} items={items} value={value} onChoose={onChoose} /></Suspense>;
}

function KeptBy({ unit, places }: { unit: Place; places: Place[] }) {
  const { keepers, error, shownAt } = useKeepers(unit, places), names = useNames();
  return (
    <>
      <p className="soft">{[unit.name, keepers.length ? t("manage.keptBy", { names: names(keepers, true) }) : t("manage.lede")].filter(Boolean).join(" · ")}</p>
      <ReadNotice error={error} what={t("read.keepers")} shownAt={shownAt} />
    </>
  );
}

function People({ unit, places, who, onWho }: { unit: Place; places: Place[] } & Shown) {
  const [own, setOwn] = useState<Who | null>(who ?? null), open = onWho ? (who ?? null) : own, setOpen = onWho ?? setOwn;
  const [find, setFind] = useState("");
  const [many, setMany] = useState(PAGE);
  const named = useDeferredValue(find.trim());
  const { people, statements, stands, whole, lacks, next, reading, ready, searching, nobody, error, stuck, shownAt, unlisted, blind, unproven, empty, able } = useReach(unit, places, named);
  const { rooms, closed, marks } = useMemo(() => {
    const there = places.filter((p) => !p.retired), some = new Set(statements.map((s) => (s.subject === "anyone" ? s.subject : s.subject.id))), each = there.flatMap((p) => [...some].map((who) => ({ room: p.kind === "room", own: stands(who, p.id), wide: above(places, p).flatMap((by) => stands(who, by.id)) }))), all = each.map(({ own }) => own), knots = each.filter(({ room }) => room).map(({ own }) => given(own));
    return {
      rooms: there.filter((p) => p.kind === "room" && readable(p)), closed: there.filter((p) => !readable(p)),
      // A mark is explained only where it is to be seen.
      marks: { talk: knots.includes("talk"), look: knots.includes("look"), all: each.some(({ room, own }) => !room && allows(given(own))), shut: all.some((own) => given(own) === "shut"), speak: all.some((own) => given(own) === "speak"), part: all.some((own) => denied(own).length === 1), waits: all.some((own) => own.some((s) => !s.in_force)),
        beneath: each.some(({ own, wide }) => held(own, wide)), keeps: [...some].some((who) => who !== "anyone" && looksAfter(stands, who, places, unit)) },
    };
  }, [places, statements, stands, unit]);
  const more = () => {
    setMany(many + PAGE);
    if (!whole && people.length < many + PAGE) next();
  };
  // Somebody whose address was opened is looked for until all were read, and drawn wherever they stand.
  const seek = !!open && open !== "anyone" && !people.some((m) => m.id === open), at = people.findIndex((m) => m.id === open);
  useEffect(() => { if (seek && ready && !whole && !reading && !named) next(); }, [seek, ready, whole, reading, named, next]);
  // That nobody is there is also what she answers to somebody who may not know it any more, so it is asked again what is theirs.
  const client = useQueryClient();
  useEffect(() => { if (empty) void client.invalidateQueries({ queryKey: q.places.queryKey }); }, [empty, client]);
  // Whoever has no proof that is strong enough changes nothing here, and the words for a room are their only way.
  const registers = unit.actions.includes("manage_members"), says = !able && places.some((p) => p.actions.includes("manage_grants"));
  const board = ready && !nobody && (people.length > 0 || (rooms.length > 0 && !named)), phone = onPhone.use(), one = people.find((m) => m.id === open);
  const drawn = (who: Who) => <Opened key={who} who={who} member={people.find((m) => m.id === who)} unit={unit} places={places} stands={stands} able={able} />;
  if (phone && open) return one || (open === "anyone" && ready) ? <Person who={open} member={one} unit={unit} places={places} stands={stands}><ReadNotice error={error} what={t("read.managed")} shownAt={shownAt} />{drawn(open)}</Person>
    : <><Head title={say("page.people")} /><ReadNotice error={error ?? stuck} what={t("read.managed")} />{!error && !stuck && (ready && whole ? <p className="soft" role="status">{t("manage.noneFound")}</p> : <Waiting what={t("read.managed")} many={5} />)}</>;
  return (
    <>
      <section className="blk">
        {/* A phone says it in words, so there is no mark to explain. */}
        {!phone && <div className="manage-legend">
          <h2>{t("manage.people")}</h2>
          {board && rooms.length > 0 && Object.values(marks).some(Boolean) && <ul>
            {marks.talk && <li><i data-given="talk" aria-hidden="true" />{t("manage.given.talk")}</li>}
            {marks.look && <li><i data-given="look" aria-hidden="true" />{t("manage.given.look")}</li>}
            {marks.speak && <li><i data-given="speak" aria-hidden="true" />{t("manage.given.speak")}</li>}
            {marks.all && <li><u aria-hidden="true" />{t("manage.legend.all")}</li>}
            {marks.shut && <li><X className="i" aria-hidden="true" />{t("manage.legend.shut")}</li>}
            {marks.part && <li><Slash className="i" aria-hidden="true" />{t("manage.legend.part")}</li>}
            {marks.waits && <li><i data-given="talk" data-pending aria-hidden="true" />{t("manage.notYet")}</li>}
            {marks.beneath && <li><i data-given="talk" data-beneath aria-hidden="true" />{t("manage.legend.beneath")}</li>}
            {marks.keeps && <li><KeyRound className="i" aria-hidden="true" />{t("manage.legend.keeps")}</li>}
          </ul>}
        </div>}
        <ReadNotice error={error} what={t("read.managed")} shownAt={shownAt} />
        <ReadNotice error={unlisted} what={t("read.people")} />
        {(people.length > MANY || !whole || find || named) && (
          <InputGroup className="manage-find">
            <InputGroupAddon><Search className="i" aria-hidden="true" /></InputGroupAddon>
            <InputGroupInput type="search" aria-label={t("manage.find")} placeholder={t("manage.find")} maxLength={64} value={find} onChange={(e) => setFind(e.target.value)} />
          </InputGroup>
        )}
        {places.filter((p) => p.listing === "unavailable").map((p) => <p className="note bad" role="status" key={p.id}>{t("manage.notListedOf", { place: nameOf(p) })}</p>)}
        {closed.length > 0 && <p className="note" role="status">{t("manage.closed", { places: listed(rooms.length ? closed.map(nameOf) : [nameOf(unit)]) })}</p>}
        {!ready && !error && <Waiting what={t("read.managed")} many={5} />}
        {blind && board && <p className="small soft">{t("manage.onlyGiven")}</p>}
        {unproven && <p className="small soft">{t("manage.unproven")}</p>}
        {board && (phone ? <Persons stands={stands} people={people.slice(0, many)} anyone={rooms.length > 0 && !named} unit={unit} rooms={rooms} places={places} /> : <Board stands={stands} people={people.slice(0, Math.max(many, at + 1))} anyone={rooms.length > 0 && !named} unit={unit} rooms={rooms} places={places} open={open} onOpen={setOpen}>{drawn}</Board>)}
        {ready && !named && !people.length && whole && !lacks && !blind && <p className="soft" role="status">{t("manage.nobodyYet")}</p>}
        {lacks && !searching && <p className="note" role="status">{t("manage.lacks")}</p>}
        {(nobody || searching) && <p className="soft" role="status">{t(nobody ? "manage.noneFound" : "manage.searching")}</p>}
        <ReadNotice error={stuck} what={t("read.managed")} />
        {ready && !searching && (people.length > many || !whole) && <Button variant="ghost" disabled={reading} onClick={more}>{whole ? tn("manage.more", people.length - many) : t("manage.others")}</Button>}
      </section>
      {/* Under what is still read it would be moved by it. */}
      {(registers || says) && (ready || !!error) && (
        <ToSay title={t(says && !registers ? "manage.addOrRemove" : "manage.addPerson")} note={t("manage.addPersonNote")} lines={[
          ...(registers ? [{ words: REGISTER, does: t("manage.toRegister") }] : []), ...(says || unit.actions.includes("manage_grants") ? [{ words: ADD, does: t("manage.toAdd") }] : []), ...(says ? [{ words: REMOVE, does: t("manage.toRemove") }] : []),
        ]} />
      )}
    </>
  );
}
