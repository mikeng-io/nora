// The way back from a platform's own sign-in page. It is read before any other part of the app: what the platform put into
// the address leaves it here, so that nothing drawn, fetched, reported or gone back to later can carry it.
import { attempt, store } from "../shell/store";

export const CALLBACK = "/self-service/methods/oidc/callback";
/** What a tab keeps while its person is at the platform. The next page that the tab loads takes it out, whichever that is. */
const KEPT = "nora/provider";
/** In its place while Nora checks the answer, so that a reload then is known for what it is. */
const CHECKING = "checking";

/** The platforms whose own sign-in this app can come back from. */
export const PROVIDERS = ["discord", "telegram"] as const;
export type ProviderName = (typeof PROVIDERS)[number];
/** `inside`: they were signed in already, and began it to do more with one of their accounts. `again`: something they wanted to do waited for it, and ended with the page. */
export type Begun = { provider: ProviderName; ceremony: string; next?: string | undefined; inside?: boolean; again?: boolean };
/** `left`: they did not go on there. `failed`: the platform could not. `over`: no sign-in that this tab began fits it. */
export type Returned = { inside: boolean; again?: boolean; provider?: ProviderName } & ({ why: "left" | "failed" | "over" } | { why: "answer"; answer: Pick<Begun, "provider" | "ceremony"> & { code: string; state: string } });

const keep = (value: string | null) => attempt(() => (value === null ? sessionStorage.removeItem(KEPT) : sessionStorage.setItem(KEPT, value)), undefined);
export const begin = (begun: Begun) => keep(JSON.stringify(begun));
/** Nora said what became of the answer, or never will. */
export const checked = () => keep(null);

function back(): Returned | null {
  const kept = attempt(() => sessionStorage.getItem(KEPT), null), { pathname, search } = location;
  keep(null);
  if (pathname.replace(/\/$/, "") !== CALLBACK) return kept === CHECKING && pathname === "/sign-in" ? { why: "over", inside: false } : null;
  const begun = attempt(() => JSON.parse(kept ?? "null") as Begun | null, null);
  // The page that signs in reads its own address as anybody could have written it.
  history.replaceState(null, "", typeof begun?.next === "string" ? `/sign-in?next=${encodeURIComponent(begun.next)}` : "/sign-in");
  const said = new URLSearchParams(search), error = said.get("error"), code = said.get("code"), state = said.get("state"), inside = !!begun?.inside, again = !!begun?.again;
  if (!begun) return { why: "over", inside };
  if (error) return { why: error === "access_denied" ? "left" : "failed", inside, again, provider: begun.provider };
  if (!code || !state) return { why: "over", inside, again };
  keep(CHECKING);
  return { why: "answer", inside, again, provider: begun.provider, answer: { provider: begun.provider, ceremony: begun.ceremony, code, state } };
}

/** Whether what somebody wanted to do ended when they left for a platform. The page that they come back to says so, and does nothing by itself. */
export const undone = store(false);

/** The secret of the link that a new Nora is set up by. It stands behind the `#`, which no server is sent, and it leaves the address in the same way. This is the only place that has it, so whoever uses this tab next finds nothing once it is forgotten here. */
let secret: string | null = null;
export function takeSecret() {
  const { pathname, hash } = location;
  if (pathname.replace(/\/$/, "") !== "/set-up" || hash.length < 2) return false;
  history.replaceState(null, "", "/set-up");
  secret = hash.slice(1);
  return true;
}
takeSecret();
/** That one, until it was used, was refused, or its page was left. */
export const secretNow = () => secret;
export const forgetSecret = () => { secret = null; };

let returned = back();
// Until here the page asks for its files without saying from where. From now on its address holds nothing.
document.querySelector("meta[name=referrer]")?.setAttribute("content", "same-origin");

/** How this tab came back, for as long as nobody took it. */
export const cameBack = () => returned;
/** The same, once. */
export function take() {
  const it = returned;
  returned = null;
  return it;
}
