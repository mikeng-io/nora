// Asks for what the control panel changes and no contract names yet (./panel.ts). Once one does, its operation goes by the generated types and leaves here.
import { acted, api } from "./client";
import type { Asked, Connecting, GiveCredential, LinkAccount, SignInThere } from "./panel";
import type { Act } from "./proposed";
import { submit } from "./submit";

/** What begins to make a connection. The answer to each comes by its id, a while later. */
export type Begins = GiveCredential | LinkAccount | SignInThere;
/** Whatever came back of an operation, by the names that ./panel.ts gives them. */
export type Told = { reason?: string | null; current?: unknown; names?: string[]; people?: number | null; resource?: string; [more: string]: unknown };
export type Came = Act & { payload?: Told };

const DOOR = "/v1/management/operations";
/** Does it in this person's name. The very same asked again after no answer is the same operation (./submit.ts), for which that remembers all that was asked. So nothing with a credential in it comes this way. */
export const change = (person: string, asked: Exclude<Asked, Begins>) => submit(DOOR, person, asked as never) as Promise<Came>;

/** Begins to make a connection. What is given is in this one request and nowhere else, so a try without an answer is not made again: whoever asked looks by its id whether it came. */
export async function begin(person: string, id: string, asked: Begins): Promise<Act & { payload?: Connecting }> {
  const answer = await (api.POST as unknown as (door: string, init: object) => Promise<{ data?: { outcome: string; payload?: Connecting }; error?: unknown; response: Response }>)(DOOR, { params: { header: { "Nora-Person": person } }, body: { ...asked, id } });
  // That she is at it is all that is wanted here.
  if (answer.data?.outcome === "pending" && answer.data.payload) return { outcome: "complete", payload: answer.data.payload };
  return acted<Connecting>(Promise.resolve(answer as Parameters<typeof acted<Connecting>>[0] extends Promise<infer A> ? A : never));
}
