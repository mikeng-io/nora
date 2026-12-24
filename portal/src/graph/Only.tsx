import { Link } from "@tanstack/react-router";
import { ArrowRight, X } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { q } from "../api/queries";
import emblem from "../../../assets/nora-emblem.svg";
import { t } from "../i18n";
import { Avatar, nameOf } from "../shell/people";
import { calledRoom } from "../shell/rooms";
import type { Graph } from "./model";
import { NORA } from "./model";

/** Whose rows, or of which room, are looked at alone, with the way back to all of them and on to their own page. */
export function Only({ who, room, graph, clear }: { who: string | undefined; room: string | undefined; graph: Graph; clear: () => void }) {
  const rooms = useQuery(q.rooms).data?.payload?.items, people = useQuery(q.people).data?.payload?.items;
  const there = rooms?.find((r) => r.id === room), person = who && who !== NORA ? graph.people.get(who) ?? people?.find((p) => p.id === who) ?? { id: who, name: null } : null;
  const name = room ? (there ? calledRoom(there) : t("graph.room")) : who === NORA ? "Nora" : person ? nameOf(person) : "";
  return (
    <div className="gonly" role="status">
      {person ? <Avatar person={person} /> : who === NORA && <img className="nv" src={emblem} alt="" />}
      <span>{t("graph.only", { name })}</span>
      {who !== NORA && <Link className="ib" to={room ? "/rooms/$id" : "/people/$id"} params={{ id: (room ?? who)! }} aria-label={t("graph.toPage", { name })} title={t("graph.toPage", { name })} viewTransition><ArrowRight className="i" aria-hidden="true" /></Link>}
      <button className="ib" onClick={clear} aria-label={t("graph.close")} title={t("graph.close")}><X className="i" aria-hidden="true" /></button>
    </div>
  );
}
