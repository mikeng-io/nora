// The days named along the edge of the cloth.

/** How many days are tried at most: more than any eye has in view. */
const TRIES = 600;
/** As fine as there is room for: months from afar, then weeks and days, and hours close by. */
export type Step = 30 | 7 | 1 | 0.25;

/** The first day to be named from a moment on: of its month, its week, or itself. */
export function firstOf(at: number, step: Step): Date {
  const d = new Date(at);
  if (step === 30) d.setDate(1);
  else if (step === 7) d.setDate(d.getDate() - ((d.getDay() + 6) % 7));
  d.setHours(0, 0, 0, 0);
  return d;
}

/** Every day a step apart that has a place, until `place` says there are no more. It ends for any eye, one that sees nothing included. */
export function ticksOf(from: Date, step: Step, most: number, place: (d: Date) => [number, number] | "none" | "end"): { d: Date; x: number; y: number }[] {
  const found: { d: Date; x: number; y: number }[] = [];
  let d = from;
  for (let i = 0; i < TRIES && found.length < most && Number.isFinite(d.getTime()); i++) {
    const at = place(d);
    if (at === "end") break;
    if (at !== "none") found.push({ d, x: at[0], y: at[1] });
    d = new Date(d);
    if (step === 30) d.setMonth(d.getMonth() + 1);
    else if (step < 1) d.setHours(d.getHours() + 6);
    else d.setDate(d.getDate() + step);
  }
  return found;
}
