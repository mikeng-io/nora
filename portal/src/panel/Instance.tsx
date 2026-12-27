import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowRight } from "lucide-react";
import { stated, type Place } from "../api/managed";
import type { Step } from "../api/panel";
import { q } from "../api/queries";
import { listed, t } from "../i18n";
import { keepsOn, knowsRooms, reader, states } from "../manage/access";
import { keepName } from "../manage/Opened";
import { Avatar, useNames } from "../shell/people";
import { Held } from "../threads/ReadNotice";
import { clock } from "../time";
import type { useSetup } from "./pages";
import { Facts, Head } from "./parts";
import { p } from "./words";

/** This Nora: who looks after her as a whole, and what runs here, which is to read: the version, the optional parts and what may be told of the host. */
export function Instance({ told, places, aside }: { told: ReturnType<typeof useSetup>; places: Place[]; aside: Step[] }) {
  const { setup } = told, named = (on: boolean) => { const some = setup!.parts.filter((x) => x.on === on); return some.length > 0 && listed(some.map((x) => t(`manage.nora.part.${x.id}`))); }, top = places.find((x) => x.kind === "instance");
  return (
    <>
      <Head title={p("page.instance")} lede={p("lede.instance")} />
      {/* Who holds a management action is told to those who give them. */}
      {top?.actions.includes("delegate") && <Keepers top={top} rooms={knowsRooms(places)} />}
      {setup ? <div className="cp-halves">
        <section><h2>{t("manage.nora.version")}</h2><Facts all={[[t("manage.nora.runs"), setup.version], [t("manage.nora.runsSince"), setup.started_at && clock(setup.started_at)]]} /></section>
        <section><h2>{t("manage.nora.parts")}</h2><Facts all={[[t("manage.nora.on"), named(true)], [t("manage.nora.off"), named(false)], [t("manage.nora.plugins"), setup.plugins.length > 0 && listed(setup.plugins)]]} /></section>
      </div> : told.data && !told.error ? <p className="soft">{p("instance.main")} {!places.some((x) => x.kind === "unit") && <Link to={"/panel/rooms/new-group" as never} className="cp-go">{p("instance.addGroup")}<ArrowRight className="i" aria-hidden="true" /></Link>}</p> : <Held read={told} what={t("read.setup")} many={4}>{() => null}</Held>}
      {/* Its page is not in the menu any more, so this is where they are found again. */}
      {aside.length > 0 && (
        <section className="blk">
          <h2>{p("instance.aside")}</h2>
          <ul className="cp-acts">{aside.map(({ id }) => <li key={id}><div><b>{p(`step.${id}`)}</b><span className="small soft">{p(`step.${id}.note`)}</span></div><Link to={`/panel/set-up/${id}` as never} className="cp-go">{p("step.takeUp")}<span className="sr"> {p(`step.${id}`)}</span><ArrowRight className="i" aria-hidden="true" /></Link></li>)}</ul>
        </section>
      )}
      <p className="small soft">{p("instance.atHost")}</p>
    </>
  );
}

/** Everybody who may manage something of the whole of it, with what. It is changed where the rest is that somebody was given. */
function Keepers({ top, rooms }: { top: Place; rooms: boolean }) {
  const read = useQuery(q.keepers(top.id, rooms)), names = useNames(), all = (read.data?.payload?.items ?? []).flatMap(stated).filter((s) => s.resource === top.id), stands = reader(all), can = keepsOn(top, rooms);
  const who = [...new Map(all.flatMap((s) => (s.subject === "anyone" ? [] : [[s.subject.id, s.subject] as const]))).values()].map((person) => ({ person, holds: can.filter((a) => states(stands(person.id, top.id), a) && !states(stands(person.id, top.id), a, "deny")) })).filter((x) => x.holds.length).sort((a, b) => b.holds.length - a.holds.length);
  return (
    <section className="blk">
      <h2>{p("instance.keepers")}</h2>
      <Held read={read} what={t("read.keepers")} many={2}>{() => (
        <ul className="cp-acts">
          {who.map(({ person, holds }) => <li key={person.id}><span className="cp-who"><Avatar person={person} /><span><b>{names([person])}</b><span className="small soft">{holds.length === can.length ? p("instance.everything") : listed(holds.map(keepName))}</span></span></span><Link to={"/panel/people" as never} search={{ who: person.id } as never} hash="instance" className="cp-go">{p("instance.change")}<span className="sr">{` ${names([person])}`}</span><ArrowRight className="i" aria-hidden="true" /></Link></li>)}
          <li><div><b>{p("instance.give")}</b><span className="small soft">{p("instance.giveNote")}</span></div><Link to={"/panel/people" as never} className="cp-go">{p("page.people")}<ArrowRight className="i" aria-hidden="true" /></Link></li>
        </ul>
      )}</Held>
    </section>
  );
}
