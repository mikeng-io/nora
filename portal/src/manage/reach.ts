import { useInfiniteQuery, useQueries, useQuery, type UseQueryResult } from "@tanstack/react-query";
import { useEffect, useMemo, useRef } from "react";
import { sampled } from "../api/demo";
import { holders, readable, stated, type Place, type Statement } from "../api/managed";
import type { Managed } from "../api/proposed";
import { q } from "../api/queries";
import { t } from "../i18n";
import { useMe } from "../shell/session";
import { holdOrder } from "../threads/heldOrder";
import { above, looksAfter, reader } from "./access";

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
  const { data: given, error: failed, dataUpdatedAt } = useQuery(q.keepers(unit.id)), { statements, error } = useAround(unit, places);
  const keepers = useMemo(() => {
    if (!given || !statements) return NONE;
    const all = [...statements, ...(given.payload?.items ?? []).flatMap(stated)], stands = reader(all);
    return known(all).filter((m) => looksAfter(stands, m.person.id, places, unit)).map((m) => m.person);
  }, [given, statements, places, unit]);
  return { keepers, error: failed ?? error, shownAt: given && statements ? dataUpdatedAt : undefined };
}

/** Everybody some statements name. No more is known of them, and maybe not even the name. */
function known(statements: Statement[]): Managed[] {
  const all = new Map<string, Managed>();
  for (const { subject } of statements) if (subject !== "anyone" && !all.has(subject.id)) all.set(subject.id, { person: { id: subject.id, name: subject.name ?? t("manage.unnamed") }, suspended: null, ready: null, accounts: [] });
  return [...all.values()];
}

/** Everybody on some pages, each once, for whoever changed while they were read may be on two of them. */
const held = (pages: Awaited<ReturnType<typeof holders>>[] = []) => new Map(pages.flatMap((p) => p.payload?.items ?? []).map((h) => [h.subject === "anyone" ? h.subject : h.subject.id, h]));

/** The people of a unit with what stands for them, some at a time, or those of them with some letters in their name. Whoever is there without a statement of their own comes last, for until all are read theirs may still be missing. */
export function useReach(unit: Place, places: Place[], named: string) {
  const me = useMe()?.person.id, around = useAround(unit, places);
  const again = (query: { state: { data?: { pages: Awaited<ReturnType<typeof holders>>[] } | undefined } }) => settling(query.state.data?.pages.flatMap((p) => p.payload?.items ?? []).flatMap(stated), places);
  const everyone = useInfiniteQuery({ ...q.holders(unit.id), refetchInterval: again });
  // Only Nora can find somebody among those who were not read yet. Until she answers they are looked for among the others.
  const asks = named !== "" && everyone.hasNextPage;
  const found = useInfiniteQuery({ ...q.holders(unit.id, named), enabled: asks, refetchInterval: again }), answered = asks && !!found.data;
  const list = answered ? found : everyone, whole = !list.hasNextPage;
  // What Nora could not read, no further page brings.
  const lacks = !!list.data?.pages.some((p) => p.payload?.complete === false);
  // Who is there and was given nothing, no route says yet.
  const there = useQuery({ ...q.managedPeople(unit.id), enabled: sampled });
  const statements = useMemo(() => {
    const all = new Map([...held(everyone.data?.pages), ...held(answered ? found.data?.pages : [])]);
    return [...(around.statements ?? NONE), ...[...all.values()].flatMap(stated)];
  }, [around.statements, everyone.data, found.data, answered]);
  const stands = useMemo(() => reader(statements), [statements]);
  const ready = !!list.data && !!around.statements, drawn = useRef(new Map<string, string[]>());
  const people = useMemo(() => {
    const more = there.data?.payload ?? NONE, about = new Map(more.map((m) => [m.person.id, m]));
    const wanted = named.toLocaleLowerCase(), has = (m: Managed) => !wanted || [m.person.name, ...m.accounts.map((a) => a.label ?? "")].some((n) => n.toLocaleLowerCase().includes(wanted));
    const byName = (a: Managed, b: Managed) => a.person.name.localeCompare(b.person.name);
    const first = known([...held(list.data?.pages).values()].flatMap(stated)).map((m) => about.get(m.person.id) ?? m), had = new Set(first.map((m) => m.person.id));
    const rest = known(around.statements ?? NONE).filter((m) => !about.has(m.person.id)).concat(more).filter((m) => !had.has(m.person.id) && has(m));
    const all = [...(answered ? first : first.filter(has)), ...(whole && !lacks ? rest.sort(byName) : [])];
    // Whoever asks, then those who look after it with them, then the rest by name; but nobody moves while more are being read.
    const rank = (m: Managed) => (m.person.id === me ? 0 : looksAfter(stands, m.person.id, places, unit) ? 1 : 2);
    if (whole && list.data?.pages.length === 1) all.sort((a, b) => rank(a) - rank(b) || byName(a, b));
    // Once they are all drawn nobody moves, whatever is given to them; whoever is new comes at the end.
    const ids = drawn.current.get(named), byId = new Map(all.map((m) => [m.person.id, m]));
    return holdOrder(ids ? { ids, pages: 0 } : null, [[...byId.keys()]]).shown.map((id) => byId.get(id)!);
  }, [list.data, around.statements, there.data, named, answered, whole, lacks, stands, places, unit, me]);
  useEffect(() => { if (ready && !there.isLoading) drawn.current.set(named, people.map((m) => m.person.id)); }, [ready, there.isLoading, named, people]);
  /** Reads the next of them. Where that failed all is read again first, for the place to go on from may be gone. */
  const next = () => void (list.isFetchNextPageError ? list.refetch().then(() => list.fetchNextPage()) : list.fetchNextPage());
  return {
    people, statements, stands, whole, lacks, next, ready, reading: list.isFetchingNextPage, searching: asks && found.isPending,
    /** Whether nobody of that name is there, which only an answer can say. */
    nobody: ready && named !== "" && !people.length && (whole || answered) && !lacks,
    error: (list.isFetchNextPageError ? null : list.error) ?? (asks && !answered ? found.error : null) ?? around.error, stuck: list.isFetchNextPageError ? list.error : null, shownAt: ready ? list.dataUpdatedAt : undefined, unlisted: there.error,
  };
}
