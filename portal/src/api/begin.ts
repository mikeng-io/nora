// The three steps behind the set-up link (./panel.ts has their shapes, for no contract names them yet). Its secret goes into the body of each and nowhere else.
import { api } from "./client";
import type { SetUpAsked, SetUpOpen, SetUpPasskey, SetUpPasskeyAsked, SetUpSessionAsked } from "./panel";

/** `used`: the link opens nothing, whatever the reason. `late`: somebody else was first. `away`: nobody could say. `unserved`: this Nora has no such step. */
export type Shut = "used" | "late" | "away" | "unserved";
async function ask<T>(step: "set-up" | "set-up-passkey" | "set-up-session", body: object): Promise<T | Shut> {
  const post = api.POST as unknown as (path: string, init: object) => Promise<{ data?: T; error?: { error?: string }; response: Response }>;
  const { data, error, response } = await post(`/v1/sign-in/${step}`, { body, referrerPolicy: "no-referrer" }).catch(() => ({ data: undefined, error: undefined, response: undefined }));
  if (data) return data;
  return response?.status === 404 && error?.error === "not_found" ? "unserved" : response?.status === 401 || response?.status === 400 ? "used" : response?.status === 409 ? "late" : "away";
}
export const openLink = (asked: SetUpAsked) => ask<SetUpOpen>("set-up", asked);
export const askPasskey = (asked: SetUpPasskeyAsked) => ask<SetUpPasskey>("set-up-passkey", asked);
/** Registers them, gives every management action and opens their session. */
export const beginSession = (asked: SetUpSessionAsked) => ask<object>("set-up-session", asked);
