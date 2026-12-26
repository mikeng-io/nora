import { Link } from "@tanstack/react-router";
import { ArrowRight, X } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { q } from "../api/queries";
import emblem from "../../../assets/nora-emblem.svg";
import { t } from "../i18n";
import { Avatar, nameOf } from "../shell/people";
import { calledRoom } from "../shell/rooms";
import type { Graph } from "./model";
import { dayLabel } from "../time";
import { FARTHEST } from "./holdings";
import { DAY, NORA } from "./model";

/** Whose rows, or of which room, are looked at alone, with the way back to all of them and on to their own page. */
export function Only({ who, room, graph, back, clear }: { who: string | undefined; room: string | undefined; graph: Graph; /** Whether it is going further back just now. */ back: boolean; clear: () => void }) {
  const rooms = useQuery(q.rooms).data?.payload?.items, people = useQuery(q.people).data?.payload?.items;
  const none = !graph.knots.some((k) => !k.faint), end = graph.since <= -FARTHEST, there = rooms?.find((r) => r.id === room), person = who && who !== NORA ? graph.people.get(who) ?? people?.find((p) => p.id === who) ?? { id: who, name: null } : null;
  const name = who === NORA ? "Nora" : person ? nameOf(person) : there ? calledRoom(there) : t("graph.room");
  // That there is nothing is said only once all of it was read, and before that how far it was.
  const says = !none || (end && !graph.whole) ? t("graph.only", { name }) : end ? t("graph.onlyNone", { name }) : back ? t("graph.onlyYet", { name }) : t("graph.onlySince", { name, day: dayLabel(graph.zero + graph.since * DAY) });
  return (
    <div className="gonly" role="status">
      {person ? <Avatar person={person} /> : who === NORA && <img className="nv" src={emblem} alt="" />}
      <span>{says}</span>
      {who !== NORA && <Link className="ib" to={who ? "/people/$id" : "/rooms/$id"} params={{ id: (who ?? room)! }} aria-label={t("graph.toPage", { name })} title={t("graph.toPage", { name })} viewTransition><ArrowRight className="i" aria-hidden="true" /></Link>}
      <button className="ib" onClick={clear} aria-label={t("graph.close")} title={t("graph.close")}><X className="i" aria-hidden="true" /></button>
    </div>
  );
}
