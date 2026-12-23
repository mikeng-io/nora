// The days named along the edge of the cloth.
import { fromWall, wall } from "../time";

/** How many days are tried at most: more than any eye has in view. */
const TRIES = 600;
/** As fine as there is room for: months from afar, then weeks and days, and hours close by. */
export type Step = 30 | 7 | 1 | 0.25;

/** The first day to be named from a moment on, as the clock shows it: of its month, its week, or itself. */
export function firstOf(at: number, step: Step): number {
  const d = new Date(wall(at));
  if (step === 30) d.setUTCDate(1);
  else if (step === 7) d.setUTCDate(d.getUTCDate() - ((d.getUTCDay() + 6) % 7));
  return d.setUTCHours(0, 0, 0, 0);
}

/** Every day a step apart that has a place, until `place` says there are no more. It ends for any eye, one that sees nothing included. */
export function ticksOf(from: number, step: Step, most: number, place: (ms: number) => [number, number] | "none" | "end"): { d: number; x: number; y: number }[] {
  const found: { d: number; x: number; y: number }[] = [], shown = new Date(from);
  for (let i = 0; i < TRIES && found.length < most && Number.isFinite(shown.getTime()); i++) {
    const d = fromWall(shown.getTime()), at = place(d);
    if (at === "end") break;
    if (at !== "none") found.push({ d, x: at[0], y: at[1] });
    if (step === 30) shown.setUTCMonth(shown.getUTCMonth() + 1);
    else shown.setTime(shown.getTime() + step * 86_400_000);
  }
  return found;
}
