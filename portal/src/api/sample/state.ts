// What the sample remembers while the page is open: picks, stops and the conversation.
// A change is announced by topic, never with its content, and the screens read again.

import { nowMs } from "../../now";
import { demo } from "../demo";
import type { components } from "../contract.gen";

export type Topic = "threads" | "conversation" | "offers" | "drafts" | "you" | "manage" | "documents" | "map" | "people" | "positions" | "music" | "pictures";
/** An event that Nora was asked for while the page was open. */
export type AddedEvent = { thread: string; title: string; room: string; from: string; to: string; where: string; invited: string[] };

export const sampleState = {
  stopped: new Set<string>(),
  /** What each person picked, by offer and person. */
  picks: new Map<string, string>([
    ["offer-dinner/person-mei", "harbour"], ["offer-dinner/person-ravi", "kiln"],
    ["offer-thread-football/person-theo", "going"], ["offer-thread-football/person-ravi", "going"], ["offer-thread-football/person-mei", "no"],
    ["offer-thread-print/person-mei", "going"], ["offer-thread-print/person-you", "going"], ["offer-thread-print/person-theo", "maybe"],
  ]),
  events: [] as AddedEvent[],
  /** Places as they were saved, renamed or, with null, removed. */
  places: new Map<string, components["schemas"]["PlaceItem"] | null>(),
  placeOperations: new Map<string, components["schemas"]["PlaceOperationItem"]>(),
  /** Beliefs their person called wrong or had forgotten: Nora hides both at once. */
  hidden: new Set<string>(),
  /** What became of each such operation, by its id, so that a second try is answered like the first. */
  intake: new Map<string, { outcome: "complete" | "rejected"; reason: "no_such_claim" | null }>(),
  endedSessions: new Set<string>(),
  notified: [{ id: "bell-laptop", label: "Firefox, Linux", session: "session-laptop", added_at: "2026-12-01T09:00:00Z" }] as { id: string; label: string; session: string; added_at: string }[],
  /** What they prove themselves with, less when it was added. */
  proofs: [{ id: "passkey:0a1b2c3d4e5f", kind: "passkey", label: "This phone", daysAgo: 30 }] as { id: string; kind: "passkey" | "second_factor"; label: string | null; daysAgo: number }[],
  unlinked: new Set<string>(),
  /** The request that is open between two accounts, once a code was brought or shown. */
  link: null as { id: string; from: "asked" | "brought"; approved: boolean; opened: number } | null,
  socialReading: true,
  /** Not answered, so that the question can be seen. */
  recognition: { state: "unanswered", since: null } as { state: "on" | "off" | "included" | "unanswered"; since: string | null; told?: boolean },
  signedInAgain: false,
  /** WhatsApp being linked again: how often the page looked, and how it ends. */
  relink: null as { id: string; key: string; looks: number; ends: string } | null,
  linkedAgain: false,
  /** Whether she is one who was only just set up, whether she answered anybody since, and whether the person brought their first chat account. */
  anew: false, answered: false, claimed: false, first: null as components["schemas"]["ClaimedAccountItem"] | null,
  /** Whether she runs without a model, for nobody gave her one yet, and when she started since the page was opened. */
  lacksModel: false, started: null as number | null,
  /** The pictures are switched on in the sample, so that they can be looked at. */
  gallery: { on: true, by: "theo" as "theo" | "you", since: null as string | null },
  /** By picture: which of its faces the signed-in person said is theirs, or that they are not in it. */
  faces: new Map<string, number | "no">(),
  /** The pictures they took away from what their face was learned from. */
  unlearned: new Set<string>(),
  looks: new Map<string, components["schemas"]["LookItem"]>(),
  /** What was put away, taken away or brought back while the page was open. */
  documents: new Map<string, "active" | "archived" | "deleted">(),
  /** For each document the versions that were made current again, in that order. */
  restored: new Map<string, number[]>(),
};

const listeners = new Set<(topic: Topic) => void>();
let quietSince: number | null = null;
demo.signalLost.subscribe(() => { quietSince = demo.signalLost.get() ? nowMs() : null; announce("positions"); });
demo.locationDown.subscribe(() => announce("positions"));
for (const which of [demo.manages, demo.oneGroup]) which.subscribe(() => announce("manage"));
demo.copies.subscribe(() => announce("pictures"));
/** Since when the sample's one lost phone has been quiet. */
export const quiet = () => quietSince;

export function announce(topic: Topic) {
  for (const l of listeners) l(topic);
}

export function onAnnounce(listener: (topic: Topic) => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
