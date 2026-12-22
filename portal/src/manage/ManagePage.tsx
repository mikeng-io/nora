import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { SegmentedControl } from "glisse";
import { Search, X } from "lucide-react";
import { useState } from "react";
import type { Managed, Place, Statement } from "../api/proposed";
import { q } from "../api/queries";
import { t, tn } from "../i18n";
import { useNames } from "../shell/people";
import { ProofAsked } from "../shell/proof";
import { useMe } from "../shell/session";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { above, looksAfter, type Who } from "./access";
import { Board } from "./Board";
import { Health } from "./Health";
import { Opened } from "./Opened";
import { ToSay } from "./parts";
import { Rooms } from "./Rooms";
import { VIEWS, type View } from "./views";

/** With more people than this there is a box to find one. */
const MANY = 12;

/** For those who look after a unit: what was given to whom in it, its rooms, and whether Nora's parts work. */
export function ManagePage({ view }: { view: View }) {
  const managed = useQuery(q.managed), people = useQuery(q.managedPeople), health = useQuery(q.health);
  const [chosen, setChosen] = useState<string | null>(null);
  const names = useNames();
  const { places = [], statements = [] } = managed.data?.payload ?? {};
  // Somebody may look after a server or a room alone; then that is the top of what they see.
  const tops = places.filter((p) => p.kind === "unit" || (p.parent === null && p.kind !== "workspace"));
  const top = tops.find((u) => u.id === chosen) ?? tops[0];
  // What lies above it, as far as it is theirs too, says something about it and is shown beside it.
  const mine = top ? [...above(places, top), ...places.filter((p) => p === top || above(places, p).includes(top))] : [];
  const everyone = known(people.data?.payload ?? [], statements.filter((s) => mine.some((p) => p.id === s.place)));
  const keepers = top ? everyone.filter((m) => looksAfter(statements, m.person.id, top.id)).map((m) => m.person) : [];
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
          <Link key={v} to="/manage" search={v === "people" ? {} : { view: v }} aria-current={v === view ? "page" : undefined} replace>
            {t(`manage.tab.${v}`)}
            {v === "health" && ill !== undefined && <i className={ill ? "lamp bad" : "lamp"} role="img" aria-label={ill ? tn("manage.ill", ill) : t("manage.allWell")} />}
          </Link>
        ))}
      </nav>
      {view === "health"
        ? <Held read={health} what={t("read.health")}>{(all) => <Health parts={all} />}</Held>
        : (
          <Held read={managed} what={t("read.managed")} none={t("manage.nothing")}>{() => top && (view === "rooms" ? <Rooms unit={top} places={mine} /> : (
            <>
              <ReadNotice error={people.error} what={t("read.people")} />
              <People people={everyone} unit={top} places={mine} statements={statements} />
            </>
          ))}</Held>
        )}
      <ProofAsked />
    </div>
  );
}

/** Everybody in reach: those Nora names, and those a statement names while she cannot be asked who is there. */
function known(people: Managed[], statements: Statement[]): Managed[] {
  const all = new Map(people.map((m) => [m.person.id, m]));
  for (const { subject } of statements) if (subject !== "anyone" && !all.has(subject.id)) all.set(subject.id, { person: subject, suspended: false, ready: null, accounts: [] });
  return [...all.values()];
}

function People({ people, unit, places, statements }: { people: Managed[]; unit: Place; places: Place[]; statements: Statement[] }) {
  const me = useMe()?.person.id;
  const [open, setOpen] = useState<Who | null>(null);
  const [find, setFind] = useState("");
  const wanted = find.trim().toLocaleLowerCase();
  // Whoever asks, then those who look after it with them, then the rest by name.
  const rank = (m: Managed) => (m.person.id === me ? 0 : looksAfter(statements, m.person.id, unit.id) ? 1 : 2);
  const shown = people.filter((m) => !wanted || [m.person.name, ...m.accounts.map((a) => a.label ?? "")].some((n) => n.toLocaleLowerCase().includes(wanted)))
    .sort((a, b) => rank(a) - rank(b) || a.person.name.localeCompare(b.person.name));
  return (
    <>
      <section className="blk">
        <div className="legend">
          <h2>{t("manage.people")}</h2>
          <ul>
            <li><i data-given="talk" aria-hidden="true" />{t("manage.given.talk")}</li>
            <li><i data-given="look" aria-hidden="true" />{t("manage.given.look")}</li>
            <li><u aria-hidden="true" />{t("manage.legend.all")}</li>
            <li><X className="i" aria-hidden="true" />{t("manage.legend.shut")}</li>
          </ul>
        </div>
        {people.length > MANY && (
          <div className="search">
            <Search className="i" aria-hidden="true" />
            <input className="input" type="search" aria-label={t("manage.find")} placeholder={t("manage.find")} value={find} onChange={(e) => setFind(e.target.value)} />
          </div>
        )}
        {places.filter((p) => p.listing === "unavailable").map((p) => <p className="note bad" role="status" key={p.id}>{t("manage.notListedOf", { place: p.name ?? "" })}</p>)}
        <Board statements={statements} people={shown} unit={unit} rooms={places.filter((p) => p.kind === "room" && !p.retired)} places={places} open={open} onOpen={setOpen}>
          {(who) => <Opened key={who} who={who} member={people.find((m) => m.person.id === who)} unit={unit} places={places} statements={statements} />}
        </Board>
      </section>
      <ToSay title={t("manage.addPerson")} note={t("manage.addPersonNote")} words={t("manage.addPersonWords")} />
    </>
  );
}
