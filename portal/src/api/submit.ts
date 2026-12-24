// Sends what somebody does to Nora, so that a second try after a lost answer does not do it twice.
import { acted, api } from "./client";
import type { paths } from "./contract.gen";
import type { Act } from "./proposed";
import { onlyHere } from "../shell/onlyHere";

type Door = "/v1/files/operations" | "/v1/intake/operations" | "/v1/management/operations" | "/v1/music/operations";
type Body<D extends Door> = paths[D]["post"]["requestBody"]["content"]["application/json"];
/** What is asked for, without the id: its kind, what it is about and the rest. */
export type Asked<D extends Door> = Body<D> extends infer O ? (O extends { id: string } ? Omit<O, "id"> : never) : never;
type Said<D extends Door> = paths[D]["post"]["responses"][200]["content"]["application/json"];
type Payload<D extends Door> = NonNullable<Said<D>["payload"]>;

/** A try that got no answer. `open`: Nora said herself that she cannot tell what became of it. */
type Try = { id: string; open: boolean };
/** Those tries by person and all they are about, then by kind. */
const unheard = new Map<string, Map<string, Try>>();
onlyHere(() => [...unheard.values()].some((tries) => tries.size > 0));

const matter = (door: Door, person: string, rest: object) => JSON.stringify([door, person, Object.entries(rest).sort()]);
/** What it is about, and which of the things asked of that it is. Each look takes the place of the one before, so all of them are about one thing. */
const told = (door: Door, person: string, { kind, ...rest }: { kind: string }) =>
  kind === "profile" ? { about: matter(door, person, { kind }), which: JSON.stringify(rest) } : { about: matter(door, person, rest), which: kind };

/** What was asked has been seen done, though no answer told so: asked again, it is meant anew. */
export function settled<D extends Door>(door: D, person: string, asked: Asked<D>) {
  const { about, which } = told(door, person, asked as { kind: string });
  unheard.get(about)?.delete(which);
}

/** Does it in this person's name. The very same asked again after no answer is the same operation; after any other answer it is a new one. */
export async function submit<D extends Door>(door: D, person: string, asked: Asked<D>): Promise<Act & { payload?: Payload<D> }> {
  const { kind } = asked as { kind: string }, { about, which } = told(door, person, asked as { kind: string });
  const before = unheard.get(about)?.get(which), id = before?.id ?? crypto.randomUUID();
  // Taken out until it is known to be unanswered, so that two pressed at once are two.
  if (kind === "profile") unheard.delete(about);
  else unheard.get(about)?.delete(which);
  const keep = (open: boolean) => void unheard.set(about, (unheard.get(about) ?? new Map<string, Try>()).set(which, { id, open: open || !!before?.open }));
  try {
    const answer = await (api.POST as unknown as (door: D, init: object) => Promise<{ data?: Said<D>; error?: unknown; response: Response }>)(door, { params: { header: { "Nora-Person": person } }, body: { ...(asked as object), id } });
    const done = await acted<Payload<D>>(Promise.resolve(answer as { data?: { outcome: Said<D>["outcome"]; payload?: Payload<D> | null }; error?: unknown; response: Response }));
    const open = ((answer.data ?? answer.error) as { outcome?: string } | undefined)?.outcome === "uncertain";
    // Neither of these did Nora write down, so the same id is still good.
    if (done.reason === "needs_proof" || done.reason === "no_second_factor") keep(false);
    // Only the record of management may stay open for good: told so twice of one id, a new one can still get it done. Elsewhere the same id settles it.
    else if (done.outcome === "unavailable") { if (!(door === "/v1/management/operations" && open && before?.open)) keep(open); }
    // This may have undone an earlier try of another kind, so that one asked again is meant anew.
    else if (done.outcome === "complete") unheard.delete(about);
    return done;
  } catch (e) {
    keep(false);
    throw e;
  }
}
