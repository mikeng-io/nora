import { useQuery } from "@tanstack/react-query";
import type { Schemas } from "../api/client";
import { Unserved } from "../api/client";
import { panel, type Connection } from "../api/panel";
import type { useSetup } from "./pages";
import { useSteady } from "./steady";

/** What how she is set up tells of a connection. Accounts and keys are not in it. */
const fromSetup = ({ id, state, since, last_message_at }: Schemas["ConnectionItem"]): Connection =>
  ({ id, kind: id === "life360" ? "positions" : "chat", name: id === "life360" ? "Life360" : id, way: "host", asks: [], account: null, bound: false, state: state === "off" ? "not_set_up" : state, since, last_written_at: last_message_at, credential: null, at_host: false, lacks: [], jobs: [], offers: [], revision: "" });

/** Every connection by its own read, and until Nora has one those that how she is set up names, with `unserved` saying that the rest is missing. `may`: whether they are theirs to see. */
export function useConnections({ setup, error: fault }: Pick<ReturnType<typeof useSetup>, "setup" | "error">, may = true) {
  const { data, error, isFetched, dataUpdatedAt } = useSteady(useQuery({ ...panel.connections, enabled: may })), without = error instanceof Unserved, unserved = without && !!setup;
  const items = !may ? [] : (data?.payload?.items ?? (unserved ? setup.connections.map(fromSetup) : []));
  // Where she can't say how she is set up either, that is why there are none, and it may do better.
  return { items, data: unserved ? { payload: { items, complete: true } } : data, error: unserved ? null : without && fault ? fault : error, unserved: unserved ? error : null, isFetched, dataUpdatedAt };
}
