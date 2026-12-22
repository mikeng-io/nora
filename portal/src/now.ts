import { sampled } from "./api/demo";
import { sampleNow, samplePace } from "./api/sample/clock";

/** The time every screen agrees on, in milliseconds: the device's, or the sample's own. */
export const nowMs: () => number = sampled ? sampleNow : Date.now;
/** How fast that time runs. */
export const pace: () => number = sampled ? samplePace : () => 1;
export const now = () => new Date(nowMs());
