import { useQuery } from "@tanstack/react-query";
import type { Schemas } from "../api/client";
import { Unserved } from "../api/client";
import { panel, type Connection } from "../api/panel";
import type { useSetup } from "./pages";
import { useSteady } from "./steady";

/** What how she is set up tells of a connection. Accounts and keys are not in it. */
const fromSetup = ({ id, state, since, last_message_at }: Schemas["ConnectionItem"]): Connection =>
  ({ id, kind: id === "life360" ? "positions" : "chat", name: id === "life360" ? "Life360" : id, way: "host", asks: [], account: null, bound: false, state: state === "off" ? "not_set_up" : state, since, last_written_at: last_message_at, credential: null, used: state !== "off", at_host: false, offers: [], trying: null, revision: "" });

/** How one stands with whether her settings use it: one that they use and that has no key is a fault, and of one that nothing uses it is not said that it works. */
export function standing({ kind, way, state, used, credential }: Connection): Connection["state"] {
  if (way !== "paste" || kind === "chat" || kind === "posts") return state;
  if (used) return state === "not_set_up" ? "no_key" : state;
  return credential && (state === "connected" || state === "unknown") ? "unused" : state;
}

/** Every connection by its own read, and until Nora has one those that how she is set up names, with `unserved` saying that the rest is missing. `may`: whether they are theirs to see. */
export function useConnections({ setup, error: fault }: Pick<ReturnType<typeof useSetup>, "setup" | "error">, may = true) {
  const { data, error, isFetched, dataUpdatedAt } = useSteady(useQuery({ ...panel.connections, enabled: may })), without = error instanceof Unserved, unserved = without && !!setup;
  const items = !may ? [] : (data?.payload?.items.map((c) => ({ ...c, state: standing(c) })) ?? (unserved ? setup.connections.map(fromSetup) : []));
  // Where she can't say how she is set up either, that is why there are none, and it may do better.
  return { items, data: unserved ? { payload: { items, complete: true } } : data, error: unserved ? null : without && fault ? fault : error, unserved: unserved ? error : null, isFetched, dataUpdatedAt };
}
