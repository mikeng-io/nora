// Asks for what the control panel changes: what the contract names, by its generated types, and what it does not name yet (./panel.ts).
import { acted, api, read, SignedOut } from "./client";
import type { AddRoom, AddUnit, Asked, ChangeResource, ClaimAccount, Connecting, Effects, GiveCredential, LinkAccount, MoveResource, RemoveResource, RestoreResource, SignInThere } from "./panel";
import type { Act } from "./proposed";
import { settled, submit } from "./submit";

/** What begins to make a connection. The answer to each comes by its id, a while later. */
export type Begins = GiveCredential | LinkAccount | SignInThere;
/** Whatever came back of an operation, by the names that ./panel.ts gives them. */
export type Told = { id?: string; outcome?: Act["outcome"] | "pending"; reason?: string | null; subject?: string | null; effects?: Effects | null; current?: unknown; names?: string[]; rule?: Partial<Record<string, string>> | null; people?: number | null; resource?: string; [more: string]: unknown };
export type Came = Act & { payload?: Told };
/** Those that Nora may ask back about before she does them. */
export type Registry = AddUnit | AddRoom | ChangeResource | MoveResource | RemoveResource | RestoreResource;

const DOOR = "/v1/management/operations", LOOK_MS = 1_500;
/** For how long the end of one is waited for that Nora has taken note of. She drops one herself that she did not take in half a minute. */
const WAITS_MS = 60_000;
/** Sends one by an id of the page's own: what she asked back about is told by the same id that it is meant, and sent again after no answer it is the same one. */
const once = (person: string, id: string, asked: Registry | ClaimAccount) => acted<Told>((api.POST as unknown as (door: string, init: object) => Parameters<typeof acted<Told>>[0])(DOOR, { params: { header: { "Nora-Person": person } }, body: { ...asked, id } }));

/** Brings a code, by an id of the page's own: it is in this request and nowhere else, so nothing here can tell that the same was asked before. Where no answer came to one that was confirmed, she is asked by its id alone what became of it, and that is what comes back: `uncertain` and `unavailable`, not attempted, as she wrote them down, or nothing where that isn't known either. */
async function claim(person: string, id: string, asked: ClaimAccount): Promise<Came> {
  const quiet = <T,>(otherwise: T) => (e: unknown): T => { if (e instanceof SignedOut) throw e; return otherwise; }, none: Came = { outcome: "unavailable" };
  const came = await once(person, id, asked).catch(quiet(none));
  if (came.outcome !== "unavailable" || !asked.confirmed) return came;
  const is = (await lookAt(id).catch(quiet(null))) as Told | null;
  return is?.outcome ? { ...none, ...(["complete", "rejected", "denied"].includes(is.outcome) && { outcome: is.outcome as Act["outcome"] }), ...(is.reason && { reason: is.reason }), payload: is } : came;
}

/** Does it in this person's name. The very same asked again after no answer is the same operation (./submit.ts), for which that remembers all that was asked. So nothing with a credential in it comes this way.
    One that Nora has only taken note of is asked after until it has ended, for which `follow` is told; it ends that by `signal`. `by` is the id of one that the page keeps itself. */
export async function change(person: string, asked: Exclude<Asked, Begins>, follow?: { noted: () => void; signal: AbortSignal }, by?: string): Promise<Came> {
  const came = (await (by ? (asked.kind === "claim_account" ? claim(person, by, asked) : once(person, by, asked as Registry)) : submit(DOOR, person, asked as never))) as Came, id = came.payload?.outcome === "pending" ? came.payload.id : undefined;
  if (!id || !follow) return came;
  follow.noted();
  for (const until = Date.now() + WAITS_MS; Date.now() < until && !follow.signal.aborted; ) {
    await new Promise((go) => setTimeout(go, LOOK_MS));
    // With the network gone for a moment it is asked again, for what was asked may be done all the same.
    const now = await read(api.GET("/v1/management/operations/{id}", { params: { path: { id } } })).catch((e) => { if (e instanceof SignedOut) throw e; return null; }), payload = now?.payload as Told | null | undefined;
    if (!payload || !payload.outcome || payload.outcome === "pending") continue;
    settled(DOOR, person, asked as never);
    return { outcome: payload.outcome, ...(payload.reason && { reason: payload.reason }), payload };
  }
  return { outcome: "unavailable" };
}

/** How one that is under way stands. */
export const lookAt = (id: string) => read(api.GET("/v1/management/operations/{id}", { params: { path: { id } } })).then(({ payload }) => payload as unknown as Connecting | null);

/** Begins to make a connection. What is given is in this one request and nowhere else, so a try without an answer is not made again: whoever asked looks by its id whether it came. */
export async function begin(person: string, id: string, asked: Begins): Promise<Act & { payload?: Connecting }> {
  const answer = await (api.POST as unknown as (door: string, init: object) => Promise<{ data?: { outcome: string; payload?: Connecting }; error?: unknown; response: Response }>)(DOOR, { params: { header: { "Nora-Person": person } }, body: { ...asked, id } });
  // That she is at it is all that is wanted here.
  if (answer.data?.outcome === "pending" && answer.data.payload) return { outcome: "complete", payload: answer.data.payload };
  return acted<Connecting>(Promise.resolve(answer as Parameters<typeof acted<Connecting>>[0] extends Promise<infer A> ? A : never));
}
