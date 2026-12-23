import { queryOptions, type QueryClient } from "@tanstack/react-query";
import { api, read, type Schemas } from "../api/client";
import { settled, submit } from "../api/submit";

type Person = Schemas["PersonRef"];
export type Mark = Schemas["MediaMark"];
type List = Schemas["media.list"];
type One = Schemas["media.item"];
type Marks = Schemas["media_marks.list"];
const DOOR = "/v1/intake/operations";

/** Finding the faces takes seconds and one picture has to wait for another, so an answer is not asked for again just because somebody looked away. */
export const marksQuery = (id: string) => queryOptions({ queryKey: ["pictures", "marks", id], queryFn: () => read(api.GET("/v1/files/media/{id}/marks", { params: { path: { id } } })), staleTime: 5 * 60_000 });

/** The marks as this person may be shown them: a name only where the picture itself carries it, a "maybe" only for whom it is meant. Any other face has no name, and nothing says why. */
export function shownMarks(marks: Mark[], people: Person[], me: string): Mark[] {
  const named = (m: Mark) => !!m.person && (m.state === "maybe_you" || m.state === "confirmed" ? m.person.id === me : people.some((p) => p.id === m.person!.id));
  return marks.flatMap((m) => (m.state === "unnamed" || named(m) ? [m] : m.box ? [{ ...m, state: "unnamed" as const, person: null }] : []));
}

/** Says of a face that it is theirs, or of a picture that they are not in it. What they say now is later than whatever they said before of the same picture, so an earlier try of the
    other that got no answer is not taken up again. */
export function say(person: string, picture: string, marks: Mark[], mark: string | null) {
  if (mark === null) for (const { id } of marks) settled(DOOR, person, { kind: "name_own_face", subject: id });
  else settled(DOOR, person, { kind: "refuse_name", subject: picture });
  return submit(DOOR, person, mark === null ? { kind: "refuse_name", subject: picture } : { kind: "name_own_face", subject: mark });
}

/** Nora said that it is done, so it shows also where she cannot be read right after. */
export function wrote(client: QueryClient, me: Person, picture: string, mark: string | null) {
  client.setQueryData(marksQuery(picture).queryKey, (was: Marks | undefined): Marks | undefined => was?.payload ? { ...was, payload: { ...was.payload, items: was.payload.items.flatMap((m) =>
    m.id === mark ? [{ ...m, state: "confirmed" as const, person: me }] : m.person?.id !== me.id ? [m] : m.box ? [{ ...m, state: "unnamed" as const, person: null }] : []) } } : was);
  if (mark !== null) return;
  const without = <T extends { id: string; people: Person[] }>(i: T): T => (i.id === picture ? { ...i, people: i.people.filter((p) => p.id !== me.id) } : i);
  // Where only their own are asked for, it does not belong any more. Every list holds whose it is at the same place of its key.
  const list = (l: List, theirs: boolean): List => (l.payload ? { ...l, payload: { ...l.payload, items: theirs ? l.payload.items.filter((i) => i.id !== picture) : l.payload.items.map(without) } } : l);
  for (const [key, was] of client.getQueriesData<List | One | { pages: List[]; pageParams: unknown[] }>({ queryKey: ["pictures"] })) {
    if (!was || key[1] === "marks") continue;
    if ("pages" in was) client.setQueryData(key, { ...was, pages: was.pages.map((l) => list(l, key[2] === me.id)) });
    else if (key[1] === "one") client.setQueryData(key, { ...was, payload: was.payload && without((was as One).payload!) });
    else client.setQueryData(key, list(was as List, key[2] === me.id));
  }
}
