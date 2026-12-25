import { Link } from "@tanstack/react-router";
import { ArrowRight, X } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { q } from "../api/queries";
import emblem from "../../../assets/nora-emblem.svg";
import { t } from "../i18n";
import { Avatar, nameOf } from "../shell/people";
import { calledRoom } from "../shell/rooms";
import type { Graph } from "./model";
import { WINDOW } from "./holdings";
import { NORA } from "./model";

/** Whose rows, or of which room, are looked at alone, with the way back to all of them and on to their own page. */
export function Only({ who, room, graph, clear }: { who: string | undefined; room: string | undefined; graph: Graph; clear: () => void }) {
  const rooms = useQuery(q.rooms).data?.payload?.items, people = useQuery(q.people).data?.payload?.items;
  const none = graph.whole && graph.since <= -WINDOW && !graph.knots.some((k) => !k.faint), there = rooms?.find((r) => r.id === room), person = who && who !== NORA ? graph.people.get(who) ?? people?.find((p) => p.id === who) ?? { id: who, name: null } : null;
  const name = who === NORA ? "Nora" : person ? nameOf(person) : there ? calledRoom(there) : t("graph.room");
  return (
    <div className="gonly" role="status">
      {person ? <Avatar person={person} /> : who === NORA && <img className="nv" src={emblem} alt="" />}
      <span>{t(none ? "graph.onlyNone" : "graph.only", { name })}</span>
      {who !== NORA && <Link className="ib" to={who ? "/people/$id" : "/rooms/$id"} params={{ id: (who ?? room)! }} aria-label={t("graph.toPage", { name })} title={t("graph.toPage", { name })} viewTransition><ArrowRight className="i" aria-hidden="true" /></Link>}
      <button className="ib" onClick={clear} aria-label={t("graph.close")} title={t("graph.close")}><X className="i" aria-hidden="true" /></button>
    </div>
  );
}
