import { useQuery } from "@tanstack/react-query";
import type { LinkProps } from "@tanstack/react-router";
import { FileText, UsersRound } from "lucide-react";
import { useMemo, type ReactNode } from "react";
import { q } from "../api/queries";
import { useWeek } from "../circle/data";
import { PlaceIcon } from "../circle/parts";
import { t } from "../i18n";
import { useThreads } from "../threads/data";
import { Spool } from "./icons";
import { Avatar, platformName, useNames } from "./people";

/** Something the person may see that has a name and a page. */
export type Known = { kind: "thread" | "person" | "place" | "room" | "document"; id: string; name: string; note: string; mark: ReactNode; to: Pick<LinkProps, "to" | "params" | "search"> };

/** Everything the person may see, by name: what the jump box goes to, `@` points at and a card opens. */
export function useRecords(): Known[] {
  const names = useNames();
  const rooms = useQuery(q.rooms).data?.payload?.items;
  const identities = useQuery(q.identities).data?.payload?.items;
  const documents = useQuery(q.documents).data?.payload?.items;
  const threads = useThreads();
  const week = useWeek();
  return useMemo((): Known[] => [
    ...threads.map((th): Known => ({ kind: "thread", id: th.id, name: th.text ?? t("threads.untitled"), note: t("jump.thread"), mark: <Spool />, to: { to: "/threads/$id", params: { id: th.id } } })),
    ...(identities ?? []).map((p): Known => ({
      kind: "person", id: p.id, name: names([{ id: p.id, name: p.display_name }]), note: t("jump.person"), mark: <Avatar person={{ id: p.id, name: p.display_name }} />,
      to: week?.tracks(0).some((tr) => tr.person.id === p.id) ? { to: "/circle", search: { who: p.id } } : { to: "/people/$id", params: { id: p.id } },
    })),
    ...(week?.read.places ?? []).map((p): Known => ({ kind: "place", id: p.id, name: p.name, note: t("jump.place"), mark: <PlaceIcon place={p} />, to: { to: "/circle", search: { place: p.id } } })),
    ...(rooms ?? []).map((r): Known => ({ kind: "room", id: r.id, name: r.name ?? t("room.unnamed"), note: platformName(r.platform), mark: <UsersRound className="i" aria-hidden="true" />, to: { to: "/rooms/$id", params: { id: r.id } } })),
    ...(documents ?? []).map((d): Known => ({ kind: "document", id: d.id, name: d.title, note: t("jump.document"), mark: <FileText className="i" aria-hidden="true" />, to: { to: "/documents/$id", params: { id: d.id } } })),
  ], [threads, identities, week, rooms, documents, names]);
}

/** Those whose name or kind holds every word typed. */
export function matching<T extends { name: string; note?: string }>(all: T[], text: string): T[] {
  const words = text.trim().toLowerCase().split(/\s+/).filter(Boolean);
  return all.filter((r) => words.every((w) => `${r.name} ${r.note ?? ""}`.toLowerCase().includes(w)));
}
