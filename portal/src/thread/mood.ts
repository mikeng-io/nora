import { store } from "../shell/store";

/** What Nora is doing, as her rosette shows it. The words beside it say the same. */
export type Mood = "away" | "resting" | "awake" | "listening" | "thinking" | "speaking";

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

export function moodOf(state: "awake" | "resting" | "unavailable" | undefined, working: boolean, by: "typed" | "spoke" | null): Mood {
  if (!state || state === "unavailable") return "away";
  if (by === "spoke") return "speaking";
  if (working) return "thinking";
  return by === "typed" ? "listening" : state;
}
