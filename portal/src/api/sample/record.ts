// What people and processes changed on the sample's Nora, as her own record tells it. What is changed while the page is open is written here too.
import type { Changed } from "../panel";
import { ago, people } from "./common";

const { you, theo } = people;
export const GROUPS = { friends: { id: "place-friends", name: "Friends" }, books: { id: "place-books", name: "Book circle" } };

const change = (id: string, hours: number, what: Changed["change"], subject: string, more: Partial<Changed> = {}): Changed =>
  ({ id, what: "change", at: ago(hours), kind: "change", group: null, outcome: "done", by: you, process: null, change: what, subject, name: null, before: null, after: null, field: null, reason: null, ...more });
let changes: Changed[] = [
  change("c1", 4, "setting", "llm.reasoning_effort", { before: null, after: "medium" }),
  change("c2", 26, "setting", "cognition.quiet_seconds", { before: null, after: 1200 }),
  change("c3", 27, "manager_given", "person-theo", { name: "Theo", group: GROUPS.books }),
  change("c4", 31, "version", "nora", { by: null, process: "release", before: "8.0.31", after: "8.1.0" }),
  change("c5", 48, "feature", "gallery", { by: theo, before: false, after: true }),
  change("c6", 73, "room_added", "room-crag-lifts", { name: "#lifts", by: null, process: "roster", group: GROUPS.friends }),
  change("c7", 24 * 9 + 1, "credential_replaced", "google_maps", { name: "Google Maps", by: theo }),
  change("c8", 24 * 9 + 2, "credential_replaced", "google_maps", { name: "Google Maps", by: theo, outcome: "failed", reason: "turned_away" }),
];
export const changesMade = () => changes;
export const forgetChanges = () => { changes = []; };

let next = 0;
/** Writes down what was just changed. */
export const record = (what: Changed["change"], subject: string, more: Partial<Changed> = {}) => { changes = [change(`now-${++next}`, 0, what, subject, more), ...changes]; };
