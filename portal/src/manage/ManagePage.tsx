import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { SegmentedControl } from "glisse";
import { Search } from "lucide-react";
import { useState } from "react";
import type { Access, Place } from "../api/proposed";
import { q } from "../api/queries";
import { t, tn } from "../i18n";
import { useNames } from "../shell/people";
import { ProofAsked } from "../shell/proof";
import { useMe } from "../shell/session";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { inTree, looksAfter, may } from "./access";
import { Board } from "./Board";
import { Changes } from "./Changes";
import { Health } from "./Health";
import { Newcomers } from "./Newcomers";
import { Opened } from "./Opened";
import { Rooms } from "./Rooms";
import { VIEWS, type View } from "./views";

/** With more people than this there is a box to find one. */
const MANY = 12;

/** For those who look after a unit: who may do what in it and why, its rooms, what was changed, and whether Nora's parts work. */
export function ManagePage({ view }: { view: View }) {
  const managed = useQuery(q.managed), access = useQuery(q.access), changes = useQuery(q.changes), health = useQuery(q.health);
  const [chosen, setChosen] = useState<string | null>(null);
  const names = useNames();
  const places = managed.data?.payload ?? [], units = places.filter((p) => p.kind === "unit");
  const unit = units.find((u) => u.id === chosen) ?? units[0];
  const mine = unit ? inTree(places).map(({ place }) => place).filter((p) => within(places, p, unit.id)) : [];
  const ill = health.data?.payload?.filter((h) => h.state !== "working").length;
  const keepers = unit && access.data?.payload?.members.filter((m) => looksAfter(m, unit.id).length > 0).map((m) => m.person);
  return (
    <div className="in wide manage-page">
      <div className="top">
        <div>
          <h1>{unit?.name ?? t("manage.title")}</h1>
          <p className="soft">{keepers?.length ? t("manage.keptBy", { names: names(keepers, true) }) : t("manage.lede")}</p>
        </div>
        {units.length > 1 && <SegmentedControl aria-label={t("manage.unit")} value={unit!.id} onValueChange={setChosen} items={units.map((u) => ({ value: u.id, label: u.name }))} />}
      </div>
      <nav className="tabs" aria-label={t("manage.title")}>
        {VIEWS.map((v) => (
          <Link key={v} to="/manage" search={v === "people" ? {} : { view: v }} aria-current={v === view ? "page" : undefined} replace>
            {t(`manage.tab.${v}`)}
            {v === "health" && ill !== undefined && <i className={ill ? "lamp bad" : "lamp"} role="img" aria-label={ill ? tn("manage.ill", ill) : t("manage.allWell")} />}
          </Link>
        ))}
      </nav>
      <ReadNotice error={managed.error} what={t("read.managed")} />
      {unit && view === "people" && <Held read={access} what={t("read.grants")}>{(a) => <People access={a} unit={unit} places={mine} />}</Held>}
      {unit && view === "rooms" && <Held read={access} what={t("read.grants")}>{(a) => <Rooms access={a} unit={unit} places={mine} />}</Held>}
      {unit && view === "changes" && <Held read={changes} what={t("read.changes")} none={t("manage.noChanges")}>{(all) => <Changes changes={all} places={places} />}</Held>}
      {view === "health" && <Held read={health} what={t("read.health")}>{(all) => <Health parts={all} />}</Held>}
      <ProofAsked />
    </div>
  );
}

const within = (places: Place[], p: Place, unit: string): boolean => p.id === unit || (!!p.parent && within(places, places.find((o) => o.id === p.parent) ?? { ...p, parent: null }, unit));

function People({ access, unit, places }: { access: Access; unit: Place; places: Place[] }) {
  const me = useMe()?.person.id;
  const seen = useQuery({ ...q.seenAccounts, enabled: may(unit, "manage_members") });
  const [open, setOpen] = useState<string | null>(null);
  const [find, setFind] = useState("");
  const rooms = places.filter((p) => p.kind === "room"), wanted = find.trim().toLocaleLowerCase();
  // Whoever asks, then those who look after it with them, then the rest by name.
  const rank = (m: Access["members"][number]) => (m.person.id === me ? 0 : looksAfter(m, unit.id).length ? 1 : 2);
  const members = access.members.filter((m) => !wanted || [m.person.name, ...m.accounts.map((a) => a.label ?? "")].some((n) => n.toLocaleLowerCase().includes(wanted)))
    .sort((a, b) => rank(a) - rank(b) || a.person.name.localeCompare(b.person.name));
  const here = seen.data?.payload?.filter((s) => places.some((p) => p.id === s.room)) ?? [];
  return (
    <>
      <ReadNotice error={seen.error} what={t("read.seen")} />
      {here.length > 0 && <Newcomers seen={here} unit={unit} places={places} />}
      <section className="blk">
        <div className="legend">
          <h2>{t("manage.people")}</h2>
          <ul aria-hidden="true">
            <li><i data-level="talk" />{t("manage.level.talk")}</li>
            <li><i data-level="look" />{t("manage.level.look")}</li>
            <li><i data-level="none" />{t("manage.level.none")}</li>
          </ul>
        </div>
        {access.members.length > MANY && (
          <div className="search">
            <Search className="i" aria-hidden="true" />
            <input className="input" type="search" aria-label={t("manage.find")} placeholder={t("manage.find")} value={find} onChange={(e) => setFind(e.target.value)} />
          </div>
        )}
        <Board access={access} members={members} unit={unit} rooms={rooms} places={places} open={open} onOpen={setOpen}>
          {(m) => <Opened key={m.person.id} member={m} unit={unit} places={places} />}
        </Board>
      </section>
    </>
  );
}
