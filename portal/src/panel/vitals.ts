import type { Schemas } from "../api/client";
import type { Connection } from "../api/panel";
import { atPresent, type HealthPart } from "../status/vitals";

type Read = Schemas["health.list"];
type Way = Pick<Connection, "id" | "state" | "since">;
/** What was read of her parts, with what is known of her accounts: one that was signed out reaches nobody, whatever the part that watches its process says. */
export const accounted = (read: Read, ways: Way[]): Read => (read.payload ? { ...read, payload: { ...read.payload, items: read.payload.items.map((part) => {
  const way = ways.find((c) => part.id === `platform.${c.id}`);
  return way?.state === "needs_you" && part.state !== "unavailable" ? { ...part, state: "unavailable", reason: "signed_out", since: way.since } : part;
}) } } : read);
/** The same as it is now. */
export const standing = (read: Read, ways: Way[], now: number): HealthPart[] => atPresent(accounted(read, ways), now);
