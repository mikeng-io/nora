// The question of who is signed in, which the page asks before the app is there (asker.js in the head of the built page).
import { attempt } from "../shell/store";

type Asked = { path: string; at: number; turn: string | null; answer: Promise<Response> };
/** How old it may be, in ms. Whatever could have changed who is here since then has it asked anew. */
const YOUNG = 10_000;

/** Its answer, once, and only where nobody has signed in or out on this device since it was asked. */
export function askedEarly({ method, url }: Pick<Request, "method" | "url">): Promise<Response> | null {
  const page = globalThis as { noraAsked?: Asked | undefined }, asked = page.noraAsked;
  if (!asked || method !== "GET" || url !== location.origin + asked.path) return null;
  page.noraAsked = undefined;
  return Date.now() - asked.at < YOUNG && asked.turn === attempt(() => localStorage.getItem("nora/turn"), null) ? asked.answer : null;
}
