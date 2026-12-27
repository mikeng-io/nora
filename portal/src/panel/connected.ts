import { useQuery } from "@tanstack/react-query";
import type { Schemas } from "../api/client";
import { Unserved } from "../api/client";
import { panel, type Connection } from "../api/panel";

/** What how she is set up tells of a connection. Accounts and keys are not in it. */
const fromSetup = ({ id, state, since, last_message_at }: Schemas["ConnectionItem"]): Connection =>
  ({ id, kind: id === "life360" ? "provider" : "chat", name: id, account: null, state: state === "off" ? "not_set_up" : state, since, last_written_at: last_message_at, credential: null });

/** Every connection by its own read, and until Nora has one those that how she is set up names, with `unserved` saying that the rest is missing. */
export function useConnections(setup: Schemas["SetupItem"] | null) {
  const read = useQuery(panel.connections), unserved = read.error instanceof Unserved && !!setup;
  const items = read.data?.payload?.items ?? (unserved ? setup.connections.map(fromSetup) : []);
  return { items, data: unserved ? { payload: { items, complete: true } } : read.data, error: unserved ? null : read.error, unserved: unserved ? read.error : null, isPending: read.isPending, dataUpdatedAt: read.dataUpdatedAt };
}
