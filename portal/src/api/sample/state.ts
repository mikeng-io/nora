// What the sample remembers while the page is open: picks, stops and the conversation.
// A change is announced by topic, never with its content, and the screens read again.

import type { Answer, MapPlace } from "../proposed";

export type Topic = "threads" | "conversation" | "offers" | "you" | "manage" | "documents" | "map";
/** An event someone added on the map while the page was open. */
export type AddedEvent = { thread: string; title: string; room: string; from: string; place: string; invited: string[] };

export const sampleState = {
  stopped: new Set<string>(),
  picks: new Map<string, string>([["person-mei", "harbour"], ["person-ravi", "kiln"]]),
  /** What each person answered to an invitation, by thread and person. */
  answers: new Map<string, Answer>(),
  events: [] as AddedEvent[],
  places: [] as MapPlace[],
  forgotten: new Set<string>(),
  disputed: new Set<string>(),
  endedSessions: new Set<string>(),
  endedGrants: new Set<string>(),
  removedPasskeys: new Set<string>(),
  socialReading: true,
  notify: false,
};

const listeners = new Set<(topic: Topic) => void>();

export function announce(topic: Topic) {
  for (const l of listeners) l(topic);
}

export function onAnnounce(listener: (topic: Topic) => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
