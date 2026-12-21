// What the sample remembers while the page is open: picks, stops and the conversation.
// A change is announced by topic, never with its content, and the screens read again.

export type Topic = "threads" | "conversation" | "offers" | "you" | "manage" | "documents";

export const sampleState = {
  stopped: new Set<string>(),
  picks: new Map<string, string>([["person-mei", "harbour"], ["person-ravi", "kiln"]]),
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
