// What Nora recorded about her own parts, for the sample. The door has a record of her platforms, the messages, the places and the activity; the others are designed.
import type { Schemas } from "../client";
import { demo } from "../demo";
import { sampleState } from "./state";
import { nowMs } from "../../now";
import { ago, nothing, ok, page } from "./common";

type Part = Schemas["RecordedHealthPart"];
type Stretch = Schemas["InterruptionItem"];
const DAY = 24, LONG = 400 * DAY, SINCE = 71 * DAY, LATELY = 16 * DAY, TOLD = 90 * DAY;
type Gap = [state: Stretch["state"], from: number, hours: number, reason?: Stretch["reason"]];
/** Hours ago and how long. While she herself is off, nothing is recorded of any part. */
const OFF: Gap = ["unknown", 40 * DAY, 9];
/** Each part by what it was, and since when it is recorded. */
const PARTS: Record<string, [gaps: Gap[], recorded?: number]> = {
  "platform.signal": [[["degraded", 25 * DAY, 1.2, "behind"], OFF], LONG],
  "platform.whatsapp": [[["unavailable", 12 * DAY, 7.4, "signed_out"], ["degraded", 33 * DAY, 0.4, "reconnecting"], OFF, ["unavailable", 58 * DAY, 26, "signed_out"]]],
  "platform.discord": [[["unavailable", 5 * DAY, 0.7], OFF, ["degraded", 63 * DAY, 3, "reconnecting"]]],
  "platform.telegram": [[OFF], LONG],
  "platform.instagram": [[["unavailable", 3 * DAY, 15, "refused"], ["degraded", 18 * DAY, 5], ["degraded", 19 * DAY, 8], OFF, ["unavailable", 51 * DAY, 40, "signed_out"], ["unavailable", 93 * DAY, 90, "signed_out"]], LONG],
  messages: [[["unavailable", 7 * DAY, 0.3]], LATELY],
  positions: [[["unavailable", 29 * DAY, 2.1, "not_answering"], OFF]],
  activity: [[OFF]],
  model: [[], LATELY], reflection: [[], LATELY], transcription: [[], LATELY], sign_in: [[], LATELY],
  files: [[["degraded", 3, 3, "behind"], ["degraded", 9 * DAY, 11, "behind"]], LATELY],
  computer: [[["unknown", 2, 2]], LATELY],
};
/** A Nora who is new has no model, and then nobody has asked it anything yet. */
const herModel = (): Gap[] => (!sampleState.anew || sampleState.answered ? [] : [sampleState.lacksModel ? ["unavailable", 0.2, 0.2, "no_model"] : ["unknown", 0.1, 0.1, "not_asked"]]);
const gaps = (id: string): Gap[] => [...(id === "platform.whatsapp" && !sampleState.linkedAgain ? [["unavailable", 5, 5, "signed_out"] as Gap] : []), ...(id === "positions" && demo.locationDown.get() ? [["unavailable", 0.2, 0.2, "not_answering"] as Gap] : []), ...(id === "model" ? herModel() : []), ...PARTS[id]![0]];

/** A Nora who is new has no account anywhere, so there is no part for one. */
/** Whoever looks after nothing is told how each part is, of most also since when, and nothing of what people do online. */
export function healthList() {
  const manages = demo.manages.get();
  return ok(page(Object.keys(PARTS).filter((id) => (manages || id !== "activity") && !(sampleState.anew && id.startsWith("platform."))).sort().map((id): Part => {
    const [state = "ok", from = 0, , reason = null] = gaps(id).find(([, begins, hours]) => begins === hours) ?? [];
    return { id, state, reason: manages || reason === "no_model" || reason === "not_asked" ? reason : null, since: state !== "ok" && from < DAY && (manages || id !== "positions") ? ago(from) : null, last_event_at: null, first_recorded_at: manages ? ago(PARTS[id]![1] ?? SINCE) : null };
  }), "id"));
}

export function interruptionList(id: string) {
  if (!demo.manages.get() || !PARTS[id]) return nothing();
  // No further back than ninety days or the first record, where a stretch may already have been going on.
  const first = Math.min(TOLD, PARTS[id][1] ?? SINCE);
  const items = gaps(id).filter(([, from, hours]) => from - hours < first).map(([state, from, hours, reason = null]): Stretch => ({ state, reason, since: ago(Math.min(from, first)), until: from === hours ? null : ago(from - hours) }));
  return ok({ ...page(items, "newest"), covers: { since: ago(first), until: new Date(nowMs()).toISOString() } });
}
