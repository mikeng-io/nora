import { sampleNow, samplePace } from "./api/sample/clock";

const useSample = import.meta.env.VITE_NORA_DATA !== "api";

/** The time every screen agrees on, in milliseconds: the device's, or the sample's own. */
export const nowMs: () => number = useSample ? sampleNow : Date.now;
/** How fast that time runs. */
export const pace: () => number = useSample ? samplePace : () => 1;
export const now = () => new Date(nowMs());
