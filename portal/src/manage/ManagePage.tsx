import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { KeyRound, Search, Slash, X } from "lucide-react";
import { useDeferredValue, useEffect, useMemo, useState } from "react";
import { readable, type Place } from "../api/managed";
import { q } from "../api/queries";
import { listed, t, tn } from "../i18n";
import { useNames } from "../shell/people";
import { Nothing, Waiting } from "../shell/states";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { Button, buttonVariants } from "@portal/ui/button";
import { InputGroup, InputGroupAddon, InputGroupInput } from "@portal/ui/input-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@portal/ui/select";
import { ToggleGroup, ToggleGroupItem } from "@portal/ui/toggle-group";
import { above, allows, denied, given, inTree, looksAfter, type Who } from "./access";
import { Board, held, nameOf } from "./Board";
import { Opened, tabStop } from "./Opened";
import { ADD, REGISTER, REMOVE, ToSay } from "./parts";
import { useKeepers, useReach } from "./reach";
import { Rooms } from "./Rooms";
import { ThisNora } from "./ThisNora";
import { VIEWS, type View } from "./views";

/** With more people than this there is a box to find one, and so many more are drawn at a time. */
const MANY = 12, PAGE = 50;
/** Names of two units that are longer than this together do not fit beside each other. */
const BESIDE = 24;
const NONE: never[] = [];

/** For those who look after a unit: what was given to whom in it, and its rooms. */
export function ManagePage({ view }: { view: View }) {
  const managed = useQuery(q.places);
  const [chosen, setChosen] = useState<Place | null>(null);
  const places = managed.data?.payload?.items ?? NONE;
  // Somebody may look after a server or a room alone; then that is the top of what they see.
  const tops = places.filter((p) => p.kind === "unit" || (p.parent === null && p.kind !== "workspace"));
  const top = tops.find((u) => u.id === chosen?.id) ?? tops[0];
  // What they looked after a moment ago and do not any more is said, and not only gone.
  const lost = managed.isSuccess && chosen && !tops.some((u) => u.id === chosen.id) ? chosen : null;
  useEffect(() => { if (!chosen && top) setChosen(top); }, [chosen, top]);
  // What lies above it, as far as it is theirs too, says something about it and is shown beside it.
  const mine = useMemo(() => (top ? [...above(places, top), top, ...inTree(places, top.id).map(({ place }) => place)] : NONE), [places, top]);
  // To anybody else nothing says that there is such a part.
  const runs = places.some((p) => p.primary && p.actions.length > 0), shown = view === "nora" && !runs ? "people" : view;
  return (
    <div className="in wide manage-page">
      <div className="top">
        <div>
          <h1>{top?.name ?? t("manage.title")}</h1>
          {top ? <KeptBy key={top.id} unit={top} places={mine} /> : <p className="soft">{t("manage.lede")}</p>}
        </div>
        {tops.length > 1 && <Tops tops={tops} value={top!.id} onChoose={(id) => setChosen(tops.find((u) => u.id === id)!)} />}
      </div>
      {(top || managed.isPending) && <nav className="tabs" aria-label={t("manage.title")}>
        {VIEWS.filter((v) => v !== "nora" || runs).map((v) => (
          <Link key={v} to="/manage" search={v === "people" ? {} : { view: v }} activeOptions={{ exact: true }} replace>
            {t(`manage.tab.${v}`)}
          </Link>
        ))}
      </nav>}
      {lost && <p className="note" role="status">{t("manage.lost", { place: nameOf(lost) })}</p>}
      <Held read={managed} what={t("read.managed")} many={5} none={t("manage.nothing")}>{() => (!top ? <Nothing>{t("manage.nothing")}</Nothing> : shown === "nora" ? <ThisNora /> : shown === "rooms" ? <Rooms key={top.id} unit={top} places={mine} /> : <People key={top.id} unit={top} places={mine} />)}</Held>
      {!top && managed.isSuccess && <p><Link to="/you" data-slot="button" className={buttonVariants({ variant: "outline" })}>{t("manage.toYou")}</Link></p>}
    </div>
  );
}

function Tops({ tops, value, onChoose }: { tops: Place[]; value: string; onChoose: (id: string) => void }) {
  const items = tops.map((u) => ({ value: u.id, label: u.name ?? t("room.unnamed") })), says = t("manage.unit");
  // Pressing the chosen one again chooses nothing, for one of them is always looked at.
  if (items.length === 2 && items.map((i) => i.label).join("").length <= BESIDE) return <ToggleGroup aria-label={says} value={[value]} onValueChange={([to]) => { if (to) onChoose(to); }}>{items.map((i) => <ToggleGroupItem key={i.value} value={i.value} {...tabStop(i.value === value)}>{i.label}</ToggleGroupItem>)}</ToggleGroup>;
  return (
    <Select items={items} value={value} onValueChange={(to) => { if (to) onChoose(to); }}>
      <SelectTrigger aria-label={says}><SelectValue /></SelectTrigger>
      <SelectContent>{items.map((i) => <SelectItem key={i.value} value={i.value}>{i.label}</SelectItem>)}</SelectContent>
    </Select>
  );
}

function KeptBy({ unit, places }: { unit: Place; places: Place[] }) {
  const { keepers, error, shownAt } = useKeepers(unit, places), names = useNames();
  return (
    <>
      <p className="soft">{keepers.length ? t("manage.keptBy", { names: names(keepers, true) }) : t("manage.lede")}</p>
      <ReadNotice error={error} what={t("read.keepers")} shownAt={shownAt} />
    </>
  );
}

function People({ unit, places }: { unit: Place; places: Place[] }) {
  const [open, setOpen] = useState<Who | null>(null);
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
  // That nobody is there is also what she answers to somebody who may not know it any more, so it is asked again what is theirs.
  const client = useQueryClient();
  useEffect(() => { if (empty) void client.invalidateQueries({ queryKey: q.places.queryKey }); }, [empty, client]);
  // Whoever has no proof that is strong enough changes nothing here, and the words for a room are their only way.
  const registers = unit.actions.includes("manage_members"), says = !able && places.some((p) => p.actions.includes("manage_grants"));
  const board = ready && !nobody && (people.length > 0 || (rooms.length > 0 && !named));
  return (
    <>
      <section className="blk">
        <div className="manage-legend">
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
        </div>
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
        {board && <Board stands={stands} people={people.slice(0, many)} anyone={rooms.length > 0 && !named} unit={unit} rooms={rooms} places={places} open={open} onOpen={setOpen}>
          {(who) => <Opened key={who} who={who} member={people.find((m) => m.id === who)} unit={unit} places={places} stands={stands} able={able} />}
        </Board>}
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
