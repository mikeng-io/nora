// What the sample remembers while the page is open: picks, stops and the conversation.
// A change is announced by topic, never with its content, and the screens read again.

import { nowMs } from "../../now";
import { demo } from "../demo";
import type { Answer, Look, MapPlace } from "../proposed";

export type Topic = "threads" | "conversation" | "offers" | "you" | "manage" | "documents" | "map" | "people" | "positions" | "music";
/** An event Nora was asked for from the map while the page was open: a thread, and nothing on the map yet. */
export type AddedEvent = { thread: string; title: string; room: string; from: string; to: string; invited: string[] };

export const sampleState = {
  stopped: new Set<string>(),
  picks: new Map<string, string>([["person-mei", "harbour"], ["person-ravi", "kiln"]]),
  /** What each person answered to an invitation, by thread and person. */
  answers: new Map<string, Answer>(),
  events: [] as AddedEvent[],
  places: [] as MapPlace[],
  renamed: new Map<string, Pick<MapPlace, "name" | "revision">>(),
  removedPlaces: new Set<string>(),
  forgotten: new Set<string>(),
  disputed: new Set<string>(),
  endedSessions: new Set<string>(),
  endedGrants: new Set<string>(),
  removedPasskeys: new Set<string>(),
  socialReading: true,
  recognition: { state: "on", since: null } as { state: "on" | "off"; since: string | null },
  signedInAgain: false,
  looks: new Map<string, Look>(),
};

const listeners = new Set<(topic: Topic) => void>();
let quietSince: number | null = null;
demo.signalLost.subscribe(() => { quietSince = demo.signalLost.get() ? nowMs() : null; announce("positions"); });
demo.locationDown.subscribe(() => announce("positions"));
demo.manages.subscribe(() => announce("manage"));
/** Since when the sample's one lost phone has been quiet. */
export const quiet = () => quietSince;

export function announce(topic: Topic) {
  for (const l of listeners) l(topic);
}

export function onAnnounce(listener: (topic: Topic) => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
