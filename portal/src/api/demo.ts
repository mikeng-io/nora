import { attempt, store } from "../shell/store";

/** Whether the sample answers. VITE_NORA_DATA=api calls Nora instead, and then nothing invented is shown. */
export const sampled = import.meta.env.VITE_NORA_DATA !== "api";

/** How the sample answers: as it is asked, only after a while, that there is nothing, or that it cannot. Kept for a reload, which shows a page from its first moment. */
export const ANSWERS = ["now", "late", "nothing", "unread"] as const;
const KEPT = "nora.sample";
const answers = store<(typeof ANSWERS)[number]>(ANSWERS.find((a) => a === attempt(() => sessionStorage.getItem(KEPT), null)) ?? "now");
answers.subscribe(() => attempt(() => sessionStorage.setItem(KEPT, answers.get()), undefined));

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
  /** Whether somebody else is first the next time that something is changed in the control panel. */
  meanwhile: store(false),
  answers,
};

/** An answer of the sample as it was chosen that it answers. */
export async function answered<T>(give: () => T): Promise<Awaited<T>> {
  if (answers.get() === "late") await new Promise((go) => setTimeout(go, 4_000));
  const got = await give();
  const how = answers.get();
  return (how === "nothing" || how === "unread") && (got as { payload?: unknown } | undefined)?.payload ? { ...got, outcome: how === "nothing" ? "nothing_found" : "unavailable", payload: null } : got;
}
