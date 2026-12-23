import { useQuery } from "@tanstack/react-query";
import type { LinkProps } from "@tanstack/react-router";
import { FileText, UsersRound } from "lucide-react";
import { useMemo, type ReactNode } from "react";
import { Unserved } from "../api/client";
import { askable, refers } from "../api/messages";
import { q } from "../api/queries";
import { useWeek } from "../circle/data";
import { PlaceIcon } from "../circle/parts";
import { t } from "../i18n";
import { useThreads } from "../threads/data";
import { Spool } from "./icons";
import { Avatar, platformName, useNames } from "./people";

/** Something the person may see that has a name and a page. */
export type Known = { kind: "thread" | "person" | "place" | "room" | "document"; id: string; name: string; note: string; mark: ReactNode; to: Pick<LinkProps, "to" | "params" | "search">; /** Whether Nora can be asked about it. */ asks: boolean };

/** Everything the person may see, by name, for whoever looks for one: what the jump box goes to and `@` points at. Of the kinds asked for: whether some are still to come, and why others cannot be read. Of a list that no route gives yet nothing is said. */
export function useNamed(kinds: readonly Known["kind"][] = ["thread", "person", "place", "room", "document"]): { known: Known[]; waits: boolean; error: unknown; /** Nora gave some of them and said that there are more. */ partly: boolean } {
  const { known, reads } = useAll(), all = kinds.map((kind) => reads[kind]), errors = all.map((r) => r.error).filter(Boolean);
  return { known, waits: all.some((r) => !r.answered && !r.error), error: errors.find((e) => !(e instanceof Unserved)), partly: all.some((r) => r.partly) };
}

/** The short form of a document's id, by which Nora's links and cards name it. */
const handleOf = (id: string) => id.replaceAll("-", "").slice(0, 12);

/** One record by its kind and id, and whether Nora answered at all when it is not there. */
export function useRecord(kind: Known["kind"], id: string): { record: Known | undefined; error: unknown; answered: boolean } {
  const { known, reads } = useAll();
  return { record: known.find((r) => r.kind === kind && (r.id === id || (kind === "document" && handleOf(r.id) === id))), ...reads[kind] };
}

function useAll() {
  const names = useNames();
  const spoken = useQuery(q.rooms);
  const rooms = spoken.data?.payload?.items;
  const people = useQuery(q.people), around = useQuery(q.positions);
  const written = useQuery(q.documents);
  const documents = written.data?.payload?.items;
  const map = useQuery(q.mapPlaces);
  const { items: threads, error, all, partly } = useThreads();
  const week = useWeek();
  // Until a route gives the people, they are those that the threads and the map show this person already.
  const unserved = people.error instanceof Unserved, given = people.data?.payload, near = around.data?.payload?.items;
  const persons = useMemo(() => (unserved ? [...new Map([...threads.flatMap((th) => th.people), ...(near ?? []).map((p) => p.person)].filter((p) => p.name).map((p) => [p.id, p])).values()] : given ?? []), [unserved, threads, near, given]);
  const known = useMemo((): Known[] => [
    ...persons.map((p): Known => ({
      kind: "person", asks: refers("person"), id: p.id, name: names([p]), note: t("jump.person"), mark: <Avatar person={p} />,
      to: week?.tracks(0).some((tr) => tr.person.id === p.id) ? { to: "/circle", search: { who: p.id } } : { to: "/people/$id", params: { id: p.id } },
    })),
    ...threads.map((th): Known => ({ kind: "thread", id: th.id, name: th.text ?? t("threads.untitled"), note: t("jump.thread"), mark: <Spool />, to: { to: "/threads/$id", params: { id: th.id } }, asks: askable.thread(th) })),
    ...(week?.read.places ?? []).map((p): Known => ({ kind: "place", id: p.id, name: p.name, note: t("jump.place"), mark: <PlaceIcon place={p} />, to: { to: "/circle", search: { place: p.id } }, asks: refers("place") })),
    ...(rooms ?? []).map((r): Known => ({ kind: "room", id: r.id, name: r.name ?? t("room.unnamed"), note: platformName(r.platform), mark: <UsersRound className="i" aria-hidden="true" />, to: { to: "/rooms/$id", params: { id: r.id } }, asks: false })),
    ...(documents ?? []).map((d): Known => ({ kind: "document", id: d.id, name: d.title, note: t("jump.document"), mark: <FileText className="i" aria-hidden="true" />, to: { to: "/documents/$id", params: { id: d.id } }, asks: askable.document(d) })),
  ], [threads, persons, week, rooms, documents, names]);
  const read = (r: { error: unknown; data?: { payload: unknown } | undefined }) => ({ error: r.error, answered: !!r.data, partly: (r.data?.payload as { complete?: boolean } | null | undefined)?.complete === false });
  const met = read(around), both = met.answered && all;
  const person = !unserved ? read(people) : { error: met.error ?? error ?? (both ? people.error : null), answered: both, partly: met.partly || partly };
  return { known, reads: { thread: { error, answered: all, partly }, person, place: read(map), room: read(spoken), document: read(written) } };
}

/** Those whose name or kind holds every word typed: first what is called just that, then what begins so, then what has a word that does. */
export function matching<T extends { name: string; note?: string }>(all: T[], text: string): T[] {
  const typed = text.trim().toLowerCase(), words = typed.split(/\s+/).filter(Boolean);
  if (!words.length) return all;
  const rank = ({ name }: T) => { const n = name.toLowerCase(); return n === typed ? 0 : n.startsWith(typed) ? 1 : n.split(/\s+/).some((w) => w.startsWith(typed)) ? 2 : 3; };
  return all.filter((r) => words.every((w) => `${r.name} ${r.note ?? ""}`.toLowerCase().includes(w))).sort((a, b) => rank(a) - rank(b));
}
