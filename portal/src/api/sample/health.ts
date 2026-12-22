// What Nora recorded about her own parts, for the sample.
import { demo } from "../demo";
import type { HealthPart, Interruption, Read } from "../proposed";
import { nowMs } from "../../now";
import { ago } from "./common";

const DAY = 24, SINCE = 71 * DAY;
type Gap = [state: Interruption["state"], from: number, hours: number, reason?: Interruption["reason"]];
/** Hours ago and how long. She was moved to another machine 40 days ago, so for a while nothing was recorded. */
const MOVED: Gap = ["unknown", 40 * DAY, 9];
const GAPS: Record<string, Gap[]> = {
  "platform.whatsapp": [["unavailable", 12 * DAY, 7.4, "signed_out"], ["degraded", 33 * DAY, 0.4, "reconnecting"], MOVED, ["unavailable", 58 * DAY, 26, "signed_out"]],
  "platform.signal": [["degraded", 25 * DAY, 1.2, "behind"], MOVED],
  "platform.discord": [["unavailable", 5 * DAY, 0.7], MOVED, ["degraded", 63 * DAY, 3, "reconnecting"]],
  "platform.telegram": [MOVED],
  "platform.instagram": [["unavailable", 3 * DAY, 15, "refused"], ["degraded", 18 * DAY, 5], ["degraded", 19 * DAY, 8], MOVED, ["unavailable", 51 * DAY, 40, "signed_out"]],
  positions: [["unavailable", 29 * DAY, 2.1, "not_answering"], MOVED],
  activity: [MOVED],
  social: [["degraded", 3, 3, "behind"], ["degraded", 9 * DAY, 11, "behind"], MOVED],
};
/** Hours since each last carried something, and since when it is recorded; these are recorded only since lately. */
const LATELY = 16 * DAY;
const PARTS: Record<string, [quiet: number, recorded?: number]> = {
  "platform.signal": [0.05], "platform.whatsapp": [0.7], "platform.discord": [2.2], "platform.telegram": [31], "platform.instagram": [6], positions: [0.02], activity: [0.3], social: [3.1],
  model: [0.05, LATELY], reflection: [20, LATELY], transcription: [27, LATELY], sign_in: [4, LATELY], files: [1.1, LATELY], computer: [52, LATELY],
};

const gaps = (id: string): Gap[] => [...(id === "positions" && demo.locationDown.get() ? [["unavailable", 0.2, 0.2, "not_answering"] as Gap] : []), ...(id === "computer" ? [["unknown", 2, 2] as Gap] : []), ...(GAPS[id] ?? [])];
const read = <T>(payload: T): Read<T> => ({ outcome: "ok", when: new Date(nowMs()).toISOString(), payload });

export const sampleHealth = {
  async health(): Promise<Read<HealthPart[]>> {
    return read(Object.entries(PARTS).map(([id, [quiet, recorded = SINCE]]) => {
      const going = gaps(id).find(([, from, hours]) => from === hours);
      return { id, state: going?.[0] ?? "ok", reason: going?.[3] ?? null, since: going ? ago(going[1]) : null, last_event_at: ago(Math.max(quiet, going?.[1] ?? 0)), recorded_since: ago(recorded) };
    }));
  },
  async interruptions(id: string): Promise<Read<{ items: Interruption[]; complete: boolean }>> {
    return read({ items: gaps(id).map(([state, from, hours, reason = null]) => ({ state, reason, from: ago(from), until: from === hours ? null : ago(from - hours) })), complete: true });
  },
};
