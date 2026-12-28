import type { Step } from "../conversation/progress";
import { store } from "../shell/store";
import type { HerState } from "../status/vitals";

/** What Nora is doing, as her rosette shows it. The words beside it say the same. */
export type Mood = "away" | "awake" | "listening" | "thinking" | "speaking";

/** What happens in the conversation, for as long as it stirs her: someone types, and her words arrive. */
export const stirred = store<"typed" | "spoke" | null>(null);
/** Each key adds to this and it dies away by itself; the rosette reads it as it draws. */
export const energy = { typed: 0, spoke: 0 };

const LASTS = { typed: 1_800, spoke: 2_600 };
let over: ReturnType<typeof setTimeout> | undefined;
export function stir(by: "typed" | "spoke") {
  energy[by] = Math.min(1, energy[by] + (by === "typed" ? 0.34 : 1));
  stirred.set(by);
  clearTimeout(over);
  over = setTimeout(() => stirred.set(null), LASTS[by]);
}

/** That she answers or works is seen here, so it counts for more than what was last recorded of her. While she gives no answer at all, that she works is only what was read before. */
export function moodOf(state: HerState | null, step: Step | null, by: "typed" | "spoke" | null): Mood {
  if (by === "spoke") return "speaking";
  if (step === "noModel") step = null; // she is there, and at nothing
  if (step && step !== "taken" && state !== "silent") return "thinking";
  if (state !== "awake" && state !== "fresh") return "away";
  if (step) return "thinking";
  return by === "typed" ? "listening" : "awake";
}
