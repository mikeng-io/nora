import { useInfiniteQuery, useQueries, useQuery, type UseQueryResult } from "@tanstack/react-query";
import { useEffect, useMemo, useRef } from "react";
import { holders, readable, stated, type people as listPeople, type Place, type Somebody, type Statement } from "../api/managed";
import { q } from "../api/queries";
import { nameOf } from "../shell/people";
import { useMe } from "../shell/session";
import { holdOrder } from "../threads/heldOrder";
import { above, knowsRooms, looksAfter, reader } from "./access";

const NONE: never[] = [];

/** How often it is read again while something is written and not in force yet, in ms. */
const SETTLING = 4_000;
/** What was given in a place that is gone is never in force, so that is not waited for. */
const settling = (all: Statement[] | undefined, places: Place[]) => (all?.some((s) => !s.in_force && !places.some((p) => p.id === s.resource && p.retired)) ? SETTLING : false);

/** Every statement on the places around one, as far as they are the viewer's to read; none of it before all of it is there, for a deny may be among what is missing. */
function useAround(unit: Place, places: Place[]) {
  return useQueries({ queries: above(places, unit).filter(readable).map((p) => ({ ...q.standing(p.id), refetchInterval: (query: { state: { data?: Statement[] | undefined } }) => settling(query.state.data, places) })), combine: gathered });
}
const gathered = (all: UseQueryResult<Statement[]>[]) => ({
  statements: all.every((r) => r.data) ? all.flatMap((r) => r.data!) : null,
  error: all.find((r) => r.error)?.error ?? null,
});

/** Those who look after a unit, however many people it has. */
export function useKeepers(unit: Place, places: Place[]) {
  const { data: given, error: failed, dataUpdatedAt } = useQuery(q.keepers(unit.id, knowsRooms(places))), { statements, error } = useAround(unit, places);
  const keepers = useMemo(() => {
    if (!given || !statements) return NONE;
    const all = [...statements, ...(given.payload?.items ?? []).flatMap(stated)], stands = reader(all);
    return known(all).filter((m) => looksAfter(stands, m.id, places, unit));
  }, [given, statements, places, unit]);
  return { keepers, error: failed ?? error, shownAt: given && statements ? dataUpdatedAt : undefined };
}

/** Everybody some statements name. No more is known of them, and maybe not even the name. */
function known(statements: Statement[]): Somebody[] {
  const all = new Map<string, Somebody>();
  for (const { subject } of statements) if (subject !== "anyone" && !all.has(subject.id)) all.set(subject.id, { ...subject, suspended: null, ready: null, accounts: [], member_lists: [] });
  return [...all.values()];
}

type Held = Awaited<ReturnType<typeof holders>>;
/** Everybody on some pages, each once, for whoever changed while they were read may be on two of them. */
const held = (pages: Held[] = []) => new Map(pages.flatMap((p) => p.payload?.items ?? []).map((h) => [h.subject === "anyone" ? h.subject : h.subject.id, h]));

const letters = (name: string) => [...name.toLowerCase()].map((c) => c.codePointAt(0)!);
/** Whether a name comes after another in Nora's own order, which goes by the letters' numbers and no language's alphabet. */
function comesAfter(name: string, other: string): boolean {
  const [a, b] = [letters(name), letters(other)], at = a.findIndex((c, i) => c !== b[i]);
  return at >= 0 && (b[at] === undefined || a[at]! > b[at]);
}
/** How many of the people who were read may be shown: those the list of what stands has come past, for both lists have the same order. */
function settled(people: Somebody[], more: boolean, pages: Held[], holding: Map<string, unknown>): number {
  const last = pages.at(-1)?.payload?.items.at(-1)?.subject, end = people.at(-1)?.name;
  // Somebody who comes after the last of them has been reached, so all of them were passed.
  if (more && last && last !== "anyone" && last.name !== null && end && comesAfter(last.name, end)) return people.length;
  return people.findLastIndex((p) => holding.has(p.id)) + 1;
}

/** Everybody within a place, or those of them with some letters in their name, some at a time. Nobody is among them before what stands for them is read too. */
function useListed(unit: Place, places: Place[], named: string, enabled: boolean) {
  const there = useInfiniteQuery({ ...q.managedPeople(unit.id, named), enabled });
  const holding = useInfiniteQuery({ ...q.holders(unit.id, named), enabled, refetchInterval: (query) => settling(query.state.data?.pages.flatMap((p) => p.payload?.items ?? []).flatMap(stated), places) });
  // Where it can't be read who is there, those are shown whom a statement names.
  const blind = !!there.error && !there.data, more = there.hasNextPage;
  const { people, behind } = useMemo(() => {
    const pages: Held[] = holding.data?.pages ?? NONE, all = held(pages), named = known([...all.values()].flatMap(stated));
    if (blind) return { people: named, behind: false };
    const people = [...new Map((there.data?.pages ?? NONE).flatMap((p: Awaited<ReturnType<typeof listPeople>>) => p.payload?.items ?? []).map((p): [string, Somebody] => [p.id, p])).values()];
    if (holding.hasNextPage) {
      const upTo = settled(people, more, pages, all);
      return { people: people.slice(0, upTo), behind: upTo < people.length || !more };
    }
    return { people: more ? people : [...people, ...named.filter((m) => !people.some((p) => p.id === m.id))], behind: false };
  }, [there.data, more, holding.data, holding.hasNextPage, blind]);
  const lists = [there, holding], stuck = lists.find((l) => l.isFetchNextPageError);
  const { isFetching, fetchNextPage } = holding, goOn = behind && !isFetching && !stuck;
  useEffect(() => { if (goOn) void fetchNextPage(); }, [goOn, fetchNextPage]);
  return {
    people, behind, blind, there, holding, stuck: stuck?.error ?? null, ready: !!holding.data && (!!there.data || blind),
    whole: !behind && !(blind ? holding : there).hasNextPage,
    // What Nora could not read, no further page brings.
    lacks: lists.some((l) => l.data?.pages.some((p) => p.payload?.complete === false)),
    reading: lists.some((l) => l.isFetchingNextPage),
    /** Reads the next of them. Where that failed all is read again first, for the place to go on from may be gone. */
    next: () => {
      const on = () => { if (!behind) void (blind ? holding : there).fetchNextPage(); };
      if (stuck) void Promise.all(lists.map((l) => l.refetch())).then(on);
      else on();
    },
  };
}

/** The people of a unit with what stands for them, some at a time, or those of them with some letters in their name. */
export function useReach(unit: Place, places: Place[], named: string) {
  const me = useMe()?.person.id, around = useAround(unit, places), everyone = useListed(unit, places, "", true);
  // Only Nora can find somebody among those who were not read yet. Until she answers they are looked for among the others.
  const asks = named !== "" && !everyone.whole, found = useListed(unit, places, named, asks), answered = asks && found.ready;
  const list = answered ? found : everyone, { whole, lacks } = list;
  const statements = useMemo(() => {
    const all = new Map([...held(everyone.holding.data?.pages), ...held(answered ? found.holding.data?.pages : [])]);
    return [...(around.statements ?? NONE), ...[...all.values()].flatMap(stated)];
  }, [around.statements, everyone.holding.data, found.holding.data, answered]);
  const stands = useMemo(() => reader(statements), [statements]);
  const ready = list.ready && !!around.statements, drawn = useRef(new Map<string, string[]>());
  const people = useMemo(() => {
    const wanted = named.toLocaleLowerCase(), has = (m: Somebody) => !wanted || !!m.name?.toLocaleLowerCase().includes(wanted);
    // Those who hold something around the unit alone are in no list of it.
    const beyond = whole && !lacks ? known(around.statements ?? NONE).filter((m) => has(m) && !list.people.some((p) => p.id === m.id)) : NONE;
    const all = [...(answered ? list.people : list.people.filter(has)), ...beyond];
    // Whoever asks, then those who look after it with them, then the rest by name; but nobody moves while more are being read.
    const rank = (m: Somebody) => (m.id === me ? 0 : looksAfter(stands, m.id, places, unit) ? 1 : 2);
    if (whole && list.there.data?.pages.length === 1) all.sort((a, b) => rank(a) - rank(b) || Number(!a.name) - Number(!b.name) || nameOf(a).localeCompare(nameOf(b)));
    // Once they are all drawn nobody moves, whatever is given to them; whoever is new comes at the end.
    const ids = drawn.current.get(named), byId = new Map(all.map((m) => [m.id, m]));
    return holdOrder(ids ? { ids, pages: 0 } : null, [[...byId.keys()]]).shown.map((id) => byId.get(id)!);
  }, [list.people, list.there.data, around.statements, named, answered, whole, lacks, stands, places, unit, me]);
  useEffect(() => { if (ready) drawn.current.set(named, people.map((m) => m.id)); }, [ready, named, people]);
  const failed = ({ holding, there }: typeof list) => holding.isFetchNextPageError || there.isFetchNextPageError ? null : holding.error;
  return {
    people, statements, stands, whole, lacks, ready, next: list.next, reading: list.reading, searching: asks && !found.ready && !found.holding.error,
    /** Whether nobody of that name is there, which only an answer can say. */
    nobody: ready && named !== "" && !people.length && whole && !lacks && !list.blind,
    error: failed(list) ?? (asks && !answered ? failed(found) : null) ?? around.error, stuck: list.stuck, shownAt: ready ? list.holding.dataUpdatedAt : undefined,
    /** Why it can't be read who is there; `blind` where only those are shown whom a statement names. */
    unlisted: list.there.isFetchNextPageError ? null : list.there.error, blind: list.blind,
    /** Whether the one who asks has the proof that every change takes. Only a plain no counts: where it is not known Nora says so when it is tried. */
    able: everyone.there.data?.pages.flatMap((p) => p.payload?.items ?? []).find((p) => p.id === me)?.ready !== false,
    /** Whether it could not be read who has a proof. */
    unproven: !!list.there.data?.pages.some((p) => p.from.failed?.includes("people.proofs")),
    /** Whether Nora answered that nobody is there, which she also does for whoever may not know it any more. */
    empty: !!everyone.there.data && everyone.there.data.pages[0]?.payload === null,
  };
}
