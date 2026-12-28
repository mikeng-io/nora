import { useQuery } from "@tanstack/react-query";
import type { Schemas } from "../api/client";
import { Unserved } from "../api/client";
import { panel, type Connection } from "../api/panel";
import { q } from "../api/queries";
import { useNow } from "../now";
import { atPresent, type HealthPart } from "../status/vitals";
import type { useSetup } from "./pages";
import { useSteady } from "./steady";

/** What how she is set up tells of a connection. Accounts and keys are not in it. */
const fromSetup = ({ id, state, since, last_message_at }: Schemas["ConnectionItem"]): Connection =>
  ({ id, kind: id === "life360" ? "positions" : "chat", name: id === "life360" ? "Life360" : id, way: "host", asks: [], account: null, bound: false, state: state === "off" ? "not_set_up" : state, since, last_written_at: last_message_at, credential: null, used: state !== "off", at_host: false, being_tried: false, offers: [], trying: null, revision: "", reason: null, health_part: null });

/** How one stands with whether her settings use it: one that they use and that has no key is a fault, and of one that nothing uses it is not said that it works. */
export function standing({ kind, way, state, used, credential }: Connection): Connection["state"] {
  if (way !== "paste" || kind === "chat" || kind === "posts") return state;
  if (used) return state === "not_set_up" ? "no_key" : state;
  return credential && (state === "connected" || state === "unwatched" || state === "unknown") ? "unused" : state;
}

/** Whether she can't answer anybody without it: of the providers of models the first is the one that answers people. */
export const answers = (one: Connection, all: Connection[]) => all.find((c) => c.kind === "models")?.id === one.id;
/** Whether a connection says already how a part of hers is. */
export const toldBy = (part: HealthPart, one: Connection, all: Connection[]) => part.id === `platform.${one.id}` || (part.id === "positions" && one.kind === "positions") || (part.id === "model" && answers(one, all));

/** For so long after its credential was given one is on its way, and not down. */
const COMES = 3 * 60_000;
/** One that Health knows more of: that nothing has shown yet how it is, or that it is down. Of what is down, and was not turned away, Nora says that it is connecting for as long as it lasts. */
function known(c: Connection, all: Connection[], parts: HealthPart[], now: number): Connection {
  const part = parts.find((x) => toldBy(x, c, all)), given = c.credential?.since;
  if (c.state === "unknown" && part?.yet) return { ...c, state: "yet" };
  return c.state === "connecting" && !c.being_tried && part?.state === "unavailable" && !(given && now - Date.parse(given) < COMES) ? { ...c, state: "not_working", part } : c;
}

/** What a page has to know of who asks and of how she is set up, to tell her connections. */
export type Asking = Pick<ReturnType<typeof useSetup>, "setup" | "error" | "keys" | "everything">;
/** Every connection by its own read. Where that is not theirs (`others`), or this Nora has none yet (`unserved`), it is those that how she is set up names, with neither accounts nor keys (`short`). `may`: whether they are theirs to see at all. */
export function useConnections({ setup, error: fault, keys }: Asking, may = true) {
  const asks = may && keys, { data, error, isFetched, dataUpdatedAt } = useSteady(useQuery({ ...panel.connections, enabled: asks })), without = asks && error instanceof Unserved;
  const { data: health } = useQuery({ ...q.health, enabled: asks }), now = useNow(), parts = health ? atPresent(health, now) : [];
  const others = may && !keys, unserved = without && !!setup, short = !!setup && (others || without);
  const items = !may ? [] : short ? setup.connections.map(fromSetup) : asks ? (data?.payload?.items.map((c, _, all) => known({ ...c, state: standing(c) }, all, parts, now)) ?? []) : [];
  // Where she can't say how she is set up either, that is why there are none, and it may do better.
  return { items, data: short ? { payload: { items, complete: true } } : asks ? data : undefined, error: short || !may ? null : (others || without) && fault ? fault : asks ? error : null, unserved: unserved ? error : null, others, short, isFetched: !asks || isFetched, dataUpdatedAt };
}
