import { attempt, store } from "../shell/store";

/** Whether the sample answers. VITE_NORA_DATA=api calls Nora instead, and then nothing invented is shown. */
export const sampled = import.meta.env.VITE_NORA_DATA !== "api";

/** How the sample answers: as it is asked, only after a while, that there is nothing, or that it cannot. Kept for a reload, which shows a page from its first moment. */
export const ANSWERS = ["now", "late", "nothing", "unread"] as const;
const KEPT = "nora.sample";
const answers = store<(typeof ANSWERS)[number]>(ANSWERS.find((a) => a === attempt(() => sessionStorage.getItem(KEPT), null)) ?? "now");
answers.subscribe(() => attempt(() => sessionStorage.setItem(KEPT, answers.get()), undefined));

/** That it is done, that somebody else is first, that Nora takes her time over it, or that she never takes it. */
export const NEXT = ["done", "first", "slow", "never"] as const;
type Next = (typeof NEXT)[number];

/** Switches for the sample data, so each state a screen must show can be seen. */
export const demo = {
  offline: store(false),
  signalLost: store(false),
  locationDown: store(false),
  signedIn: store(true),
  manages: store(true),
  /** Whether that is one group alone and nothing of Nora herself. */
  oneGroup: store(false),
  copies: store(true),
  /** What happens to the next change that is asked for in the control panel. */
  next: store<Next>("done"),
  /** Whether only what the first release serves of the control panel is there. */
  first: store(false),
  answers,
};

/** An answer of the sample as it was chosen that it answers. */
export async function answered<T>(give: () => T): Promise<Awaited<T>> {
  if (answers.get() === "late") await new Promise((go) => setTimeout(go, 4_000));
  const got = await give();
  const how = answers.get();
  return (how === "nothing" || how === "unread") && (got as { payload?: unknown } | undefined)?.payload ? { ...got, outcome: how === "nothing" ? "nothing_found" : "unavailable", payload: null } : got;
}

/** Whether this is what happens to the next change. It then happens once. */
export const befalls = (what: Next) => { const is = demo.next.get() === what; if (is) demo.next.set("done"); return is; };
