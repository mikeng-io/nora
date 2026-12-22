import { useEffect, useReducer } from "react";
import { sampled } from "./api/demo";
import { sampleNow, samplePace } from "./api/sample/clock";

/** The time every screen agrees on, in milliseconds: the device's, or the sample's own. */
export const nowMs: () => number = sampled ? sampleNow : Date.now;
/** How fast that time runs. */
export const pace: () => number = sampled ? samplePace : () => 1;
export const now = () => new Date(nowMs());

/** The time, told again often enough for what a page says of now while nothing new is read. */
export function useNow(): number {
  const [, beat] = useReducer((n: number) => n + 1, 0);
  useEffect(() => { const each = setInterval(beat, 30_000 / pace()); return () => clearInterval(each); }, []);
  return nowMs();
}
