import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { SegmentedControl } from "glisse";
import { Search, Slash, X } from "lucide-react";
import { useMemo, useState } from "react";
import { readable, type Managed, type Place, type Statement } from "../api/proposed";
import { q } from "../api/queries";
import { listed, t, tn } from "../i18n";
import { useNames } from "../shell/people";
import { ProofAsked } from "../shell/proof";
import { useMe } from "../shell/session";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { above, denied, given, inTree, looksAfter, reader, type Stands, type Who } from "./access";
import { Board, called } from "./Board";
import { Health } from "./Health";
import { Opened } from "./Opened";
import { ToSay } from "./parts";
import { Rooms } from "./Rooms";
import { VIEWS, type View } from "./views";

/** With more people than this there is a box to find one, and so many more are drawn at a time. */
const MANY = 12, PAGE = 50;
const NONE: never[] = [];

/** For those who look after a unit: what was given to whom in it, its rooms, and whether Nora's parts work. */
export function ManagePage({ view }: { view: View }) {
  const managed = useQuery(q.managed), health = useQuery(q.health);
  const [chosen, setChosen] = useState<string | null>(null);
  const names = useNames();
  const { places = NONE, statements = NONE } = managed.data?.payload ?? {};
  // Somebody may look after a server or a room alone; then that is the top of what they see.
  const tops = places.filter((p) => p.kind === "unit" || (p.parent === null && p.kind !== "workspace"));
  const top = tops.find((u) => u.id === chosen) ?? tops[0];
  const people = useQuery({ ...q.managedPeople(top?.id ?? ""), enabled: !!top });
  // What lies above it, as far as it is theirs too, says something about it and is shown beside it.
  const mine = useMemo(() => (top ? [...above(places, top), top, ...inTree(places, top.id).map(({ place }) => place)] : NONE), [places, top]);
  const stands = useMemo(() => reader(statements), [statements]);
  const everyone = useMemo(() => { const ids = new Set(mine.map((p) => p.id)); return known(people.data?.payload ?? NONE, statements.filter((s) => ids.has(s.place))); }, [people.data, statements, mine]);
  const keepers = top ? everyone.filter((m) => looksAfter(stands, m.person.id, mine, top)).map((m) => m.person) : [];
  const ill = health.data?.payload?.filter((h) => h.state !== "working").length;
  return (
    <div className="in wide manage-page">
      <div className="top">
        <div>
          <h1>{top?.name ?? t("manage.title")}</h1>
          <p className="soft">{keepers.length ? t("manage.keptBy", { names: names(keepers, true) }) : t("manage.lede")}</p>
        </div>
        {tops.length > 1 && <SegmentedControl aria-label={t("manage.unit")} value={top!.id} onValueChange={setChosen} items={tops.map((u) => ({ value: u.id, label: u.name ?? t("room.unnamed") }))} />}
      </div>
      <nav className="tabs" aria-label={t("manage.title")}>
        {VIEWS.map((v) => (
          <Link key={v} to="/manage" search={v === "people" ? {} : { view: v }} activeOptions={{ exact: true }} replace>
            {t(`manage.tab.${v}`)}
            {v === "health" && ill !== undefined && <i className={ill ? "lamp bad" : "lamp"} role="img" aria-label={ill ? tn("manage.ill", ill) : t("manage.allWell")} />}
          </Link>
        ))}
      </nav>
      {view === "health"
        ? <Held read={health} what={t("read.health")}>{(all) => <Health parts={all} />}</Held>
        : (
          <Held read={managed} what={t("read.managed")} none={t("manage.nothing")}>{() => (!top ? <p className="soft">{t("manage.nothing")}</p> : view === "rooms" ? <Rooms key={top.id} unit={top} places={mine} /> : (
            <>
              <ReadNotice error={people.error} what={t("read.people")} />
              <People key={top.id} people={everyone} unit={top} places={mine} stands={stands} />
            </>
          ))}</Held>
        )}
      <ProofAsked />
    </div>
  );
}

/** Everybody in reach: those Nora names, and those a statement names while she cannot be asked who is there. Of these no more is known, and maybe not even the name. */
function known(people: Managed[], statements: Statement[]): Managed[] {
  const all = new Map(people.map((m) => [m.person.id, m]));
  for (const { subject } of statements) if (subject !== "anyone" && !all.has(subject.id)) all.set(subject.id, { person: { id: subject.id, name: subject.name ?? t("manage.unnamed") }, suspended: null, ready: null, accounts: [] });
  return [...all.values()];
}

function People({ people, unit, places, stands }: { people: Managed[]; unit: Place; places: Place[]; stands: Stands }) {
  const me = useMe()?.person.id;
  const [open, setOpen] = useState<Who | null>(null);
  const [find, setFind] = useState("");
  const [many, setMany] = useState(PAGE);
  const wanted = find.trim().toLocaleLowerCase();
  // Whoever asks, then those who look after it with them, then the rest by name.
  const rank = (m: Managed) => (m.person.id === me ? 0 : looksAfter(stands, m.person.id, places, unit) ? 1 : 2);
  const shown = people.filter((m) => !wanted || [m.person.name, ...m.accounts.map((a) => a.label ?? "")].some((n) => n.toLocaleLowerCase().includes(wanted)))
    .sort((a, b) => rank(a) - rank(b) || a.person.name.localeCompare(b.person.name));
  const { rooms, closed, marks } = useMemo(() => {
    const there = places.filter((p) => !p.retired), all = there.flatMap((p) => [...people.map((m) => m.person.id), "anyone"].map((who) => stands(who, p.id)));
    return {
      rooms: there.filter((p) => p.kind === "room" && readable(p)), closed: there.filter((p) => !readable(p)),
      // What is seldom is explained only where it is to be seen.
      marks: { speak: all.some((own) => given(own) === "speak"), part: all.some((own) => denied(own).length === 1), waits: all.some((own) => own.some((s) => !s.in_force)) },
    };
  }, [places, people, stands]);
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
        {people.length > MANY && (
          <div className="search">
            <Search className="i" aria-hidden="true" />
            <input className="input" type="search" aria-label={t("manage.find")} placeholder={t("manage.find")} value={find} onChange={(e) => setFind(e.target.value)} />
          </div>
        )}
        {places.filter((p) => p.listing === "unavailable").map((p) => <p className="note bad" role="status" key={p.id}>{t("manage.notListedOf", { place: p.name ?? "" })}</p>)}
        {closed.length > 0 && <p className="note" role="status">{t("manage.closed", { places: listed(rooms.length ? closed.map(called) : [called(unit)]) })}</p>}
        <Board stands={stands} people={shown.slice(0, many)} unit={unit} rooms={rooms} places={places} open={open} onOpen={setOpen}>
          {(who) => <Opened key={who} who={who} member={people.find((m) => m.person.id === who)} unit={unit} places={places} stands={stands} />}
        </Board>
        {shown.length > many && <button type="button" className="b q" onClick={() => setMany(many + PAGE)}>{tn("manage.more", shown.length - many)}</button>}
      </section>
      {unit.actions.includes("manage_members") && <ToSay title={t("manage.addPerson")} note={t("manage.addPersonNote")} words={t("manage.addPersonWords")} />}
    </>
  );
}
