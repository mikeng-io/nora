import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { SegmentedControl } from "glisse";
import { Search, Slash, X } from "lucide-react";
import { useDeferredValue, useMemo, useState } from "react";
import { sampled } from "../api/demo";
import { readable, type Place } from "../api/managed";
import { q } from "../api/queries";
import { listed, t, tn } from "../i18n";
import { useNames } from "../shell/people";
import { Nothing, Waiting } from "../shell/states";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { above, denied, given, inTree, type Who } from "./access";
import { Board, called, nameOf } from "./Board";
import { Opened } from "./Opened";
import { ToSay } from "./parts";
import { useKeepers, useReach } from "./reach";
import { Rooms } from "./Rooms";
import { Lamp, Status } from "./Status";
import { VIEWS, type View } from "./views";

/** With more people than this there is a box to find one, and so many more are drawn at a time. */
const MANY = 12, PAGE = 50;
const NONE: never[] = [];

/** For those who look after a unit: what was given to whom in it, its rooms, and whether Nora's parts work. */
export function ManagePage({ view }: { view: View }) {
  const managed = useQuery(q.places), health = useQuery(q.health);
  const [chosen, setChosen] = useState<string | null>(null);
  const places = managed.data?.payload?.items ?? NONE;
  // Somebody may look after a server or a room alone; then that is the top of what they see.
  const tops = places.filter((p) => p.kind === "unit" || (p.parent === null && p.kind !== "workspace"));
  const top = tops.find((u) => u.id === chosen) ?? tops[0];
  // What lies above it, as far as it is theirs too, says something about it and is shown beside it.
  const mine = useMemo(() => (top ? [...above(places, top), top, ...inTree(places, top.id).map(({ place }) => place)] : NONE), [places, top]);
  return (
    <div className="in wide manage-page">
      <div className="top">
        <div>
          <h1>{top?.name ?? t("manage.title")}</h1>
          {top ? <KeptBy key={top.id} unit={top} places={mine} /> : <p className="soft">{t("manage.lede")}</p>}
        </div>
        {tops.length > 1 && <SegmentedControl aria-label={t("manage.unit")} value={top!.id} onValueChange={setChosen} items={tops.map((u) => ({ value: u.id, label: u.name ?? t("room.unnamed") }))} />}
      </div>
      <nav className="tabs" aria-label={t("manage.title")}>
        {VIEWS.map((v) => (
          <Link key={v} to="/manage" search={v === "people" ? {} : { view: v }} activeOptions={{ exact: true }} replace>
            {t(`manage.tab.${v}`)}
            {v === "status" && health.data && <Lamp read={health.data} />}
          </Link>
        ))}
      </nav>
      {view === "status"
        ? <Held read={health} what={t("read.health")} many={6} none={t("status.nothing")}>{() => <Status read={health.data!} />}</Held>
        : (
          <Held read={managed} what={t("read.managed")} many={5} none={t("manage.nothing")}>{() => (!top ? <Nothing>{t("manage.nothing")}</Nothing> : view === "rooms" ? <Rooms key={top.id} unit={top} places={mine} /> : <People key={top.id} unit={top} places={mine} />)}</Held>
        )}
    </div>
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
  const { people, statements, stands, whole, lacks, next, reading, ready, searching, nobody, error, stuck, shownAt, unlisted } = useReach(unit, places, named);
  const { rooms, closed, marks } = useMemo(() => {
    const there = places.filter((p) => !p.retired), some = new Set(statements.map((s) => (s.subject === "anyone" ? s.subject : s.subject.id))), all = there.flatMap((p) => [...some].map((who) => stands(who, p.id)));
    return {
      rooms: there.filter((p) => p.kind === "room" && readable(p)), closed: there.filter((p) => !readable(p)),
      // What is seldom is explained only where it is to be seen.
      marks: { speak: all.some((own) => given(own) === "speak"), part: all.some((own) => denied(own).length === 1), waits: all.some((own) => own.some((s) => !s.in_force)) },
    };
  }, [places, statements, stands]);
  const more = () => {
    setMany(many + PAGE);
    if (!whole && people.length < many + PAGE) next();
  };
  return (
    <>
      <section className="blk">
        <div className="manage-legend">
          <h2>{t("manage.people")}</h2>
          <ul>
            <li><i data-given="talk" aria-hidden="true" />{t("manage.given.talk")}</li>
            <li><i data-given="look" aria-hidden="true" />{t("manage.given.look")}</li>
            {marks.speak && <li><i data-given="speak" aria-hidden="true" />{t("manage.given.speak")}</li>}
            <li><u aria-hidden="true" />{t("manage.legend.all")}</li>
            <li><X className="i" aria-hidden="true" />{t("manage.legend.shut")}</li>
            {marks.part && <li><Slash className="i" aria-hidden="true" />{t("manage.legend.part")}</li>}
            {marks.waits && <li><i data-given="talk" data-pending aria-hidden="true" />{t("manage.notYet")}</li>}
          </ul>
        </div>
        <ReadNotice error={error} what={t("read.managed")} shownAt={shownAt} />
        <ReadNotice error={unlisted} what={t("read.people")} />
        {(people.length > MANY || !whole || find || named) && (
          <div className="search">
            <Search className="i" aria-hidden="true" />
            <input className="input" type="search" aria-label={t("manage.find")} placeholder={t("manage.find")} maxLength={64} value={find} onChange={(e) => setFind(e.target.value)} />
          </div>
        )}
        {places.filter((p) => p.listing === "unavailable").map((p) => <p className="note bad" role="status" key={p.id}>{t("manage.notListedOf", { place: nameOf(p) })}</p>)}
        {closed.length > 0 && <p className="note" role="status">{t("manage.closed", { places: listed(rooms.length ? closed.map(called) : [called(unit)]) })}</p>}
        {!ready && !error && <Waiting what={t("read.managed")} many={5} />}
        {!sampled && ready && (rooms.length > 0 || people.length > 0) && <p className="small soft">{t("manage.onlyGiven")}</p>}
        {ready && (rooms.length > 0 || people.length > 0) && <Board stands={stands} people={people.slice(0, many)} unit={unit} rooms={rooms} places={places} open={open} onOpen={setOpen}>
          {(who) => <Opened key={who} who={who} member={people.find((m) => m.person.id === who)} unit={unit} places={places} stands={stands} />}
        </Board>}
        {lacks && !searching && <p className="note" role="status">{t("manage.lacks")}</p>}
        {(nobody || searching) && <p className="soft" role="status">{t(nobody ? "manage.noneFound" : "manage.searching")}</p>}
        <ReadNotice error={stuck} what={t("read.managed")} />
        {ready && !searching && (people.length > many || !whole) && <button type="button" className="b q" disabled={reading} onClick={more}>{whole ? tn("manage.more", people.length - many) : t("manage.others")}</button>}
      </section>
      {unit.actions.includes("manage_members") && <ToSay title={t("manage.addPerson")} note={t("manage.addPersonNote")} words={t("manage.addPersonWords")} />}
    </>
  );
}
