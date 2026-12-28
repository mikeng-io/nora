// The three steps behind the set-up link. Its secret goes into the body of each and nowhere else.
import { api, type Schemas } from "./client";

/** Why a step gave nothing. `used`: the link opens nothing, whatever the reason. `refused`: what was sent with it was not taken, and the link is still good. `late`: somebody else was first. `elsewhere`: the page is not open at her own address. `away`: nobody could say. `unserved`: this Nora has no such step. */
export type No = "used" | "refused" | "late" | "elsewhere" | "away" | "unserved";
const WHY: Partial<Record<number, No>> = { 400: "refused", 401: "used", 403: "refused", 409: "late" };
async function came<T>(step: Promise<{ data?: T; error?: unknown; response: Response }>): Promise<T | No> {
  const { data, error, response } = await step.catch(() => ({ data: undefined, error: undefined, response: undefined })), said = (error as { error?: unknown } | undefined)?.error;
  if (data) return data;
  return (response && (said === "forbidden" ? "elsewhere" : response.status === 404 && said === "not_found" ? "unserved" : WHY[response.status])) ?? "away";
}
const alone = { referrerPolicy: "no-referrer" } as const;
/** Whether it still opens something. Asking uses nothing up. */
export const openLink = (body: Schemas["sign_in.set-up.request"]) => came(api.POST("/v1/sign-in/set-up", { body, ...alone }));
/** What a device needs to make a passkey for somebody called so. */
export const askPasskey = (body: Schemas["sign_in.set-up-passkey.request"]) => came(api.POST("/v1/sign-in/set-up-passkey", { body, ...alone }));
/** Registers whoever made it, gives them every management action, uses the link up and opens their session. */
export const beginSession = (body: Schemas["sign_in.set-up-session.request"]) => came(api.POST("/v1/sign-in/set-up-session", { body, ...alone }));
/** What somebody may be called at most, as the contract has it. */
export const NAME_MOST = 64;
