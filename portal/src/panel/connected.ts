import { useQuery } from "@tanstack/react-query";
import type { Schemas } from "../api/client";
import { Unserved } from "../api/client";
import { panel, type Connection, type Standing } from "../api/panel";
import { q } from "../api/queries";
import { useNow } from "../now";
import { atPresent, type HealthPart, type Stand } from "../status/vitals";
import type { useSetup } from "./pages";
import { useSteadyRead } from "./steady";
import type { Word } from "./words";

/** What each state of a connection comes to in the words of all pages, and what more there is to say of it where nothing beside it does. */
export const STANDS: Record<Standing, [Stand, Word?]> = {
  connected: ["works"], partly: ["slow"], needs_you: ["needs_you"], waiting: ["needs_you"], no_key: ["needs_you"], not_working: ["down"], paused: ["off", "state.paused"], not_set_up: ["off", "state.not_set_up"], unused: ["off", "state.unused"], connecting: ["unchecked", "state.connecting"], unknown: ["unchecked"], unwatched: ["unchecked"], yet: ["unchecked"],
};
/** A state that only a newer Nora knows is one that nobody here can tell of. */
export const known = (state: Standing): Standing => (Object.hasOwn(STANDS, state) ? state : "unknown");

/** What how she is set up tells of a connection. Accounts and keys are not in it. `unserved`: whoever sees it may manage those, but this Nora does not tell of them yet, nor so what she offers. */
const fromSetup = ({ id, state, since, last_message_at }: Schemas["ConnectionItem"], unserved: boolean): Connection =>
  ({ id, kind: id === "life360" ? "positions" : "chat", name: id === "life360" ? "Life360" : id, way: "host", asks: [], account: null, bound: false, state: state === "off" ? "not_set_up" : known(state), since, last_written_at: last_message_at, credential: null, used: state !== "off", at_host: false, being_tried: false, offers: unserved && id === "whatsapp" && state === "needs_you" ? ["relink"] : [], trying: null, revision: "", reason: null, health_part: id === "life360" ? "positions" : `platform.${id}` });

/** How one stands with whether her settings use it: one that they use and that has no key is a fault, and of one that nothing uses it is not said that it works. */
export function standing({ kind, way, state: told, reason, used, credential }: Connection): Connection["state"] {
  const state = known(told);
  if (state === "unknown" && reason === "not_asked") return "yet";
  if (way !== "paste" || kind === "chat" || kind === "posts") return state;
  if (used) return state === "not_set_up" ? "no_key" : state;
  return credential && (state === "connected" || state === "unwatched" || state === "unknown") ? "unused" : state;
}

/** A connection with what her health has of it. `slow`: she is let in there, and it works late or only in part. */
export type Way = Connection & { slow?: boolean };
/** So one fault is one state with one reason wherever it is told: the connections don't say of one that it is slow, and the short read of one that is out says no why. */
function asHealth(way: Connection, parts: HealthPart[]): Way {
  const part = parts.find((x) => x.id === way.health_part);
  if (part?.state === "degraded" && (way.state === "connected" || way.state === "partly")) return { ...way, slow: true, reason: part.reason };
  return part?.state === "unavailable" && !way.reason && (way.state === "needs_you" || way.state === "not_working") ? { ...way, reason: part.reason } : way;
}

/** Whether an account or a key is given at its own page, or the phone that she had is linked again: where Nora offers that, and while something is being tried there. */
export const takes = ({ offers, being_tried: tried }: Connection) => tried || offers.some((o) => o === "connect" || o === "replace" || o === "relink");
/** Whether she can't answer anybody without it. */
export const answers = ({ health_part: part }: Connection) => part === "model";
/** Whether somebody paused the key that she answers with, so that she can't. */
export const halted = (one: Connection) => one.state === "paused" && answers(one);
/** Whether somebody has to do something there. */
export const needs = (state: Standing) => state === "needs_you" || state === "waiting" || state === "no_key";
/** Whether whoever sees this one can mend it at its own page. The way there stands beside it, and it is they who are asked to. */
export const mendable = (one: Connection) => (needs(one.state) && takes(one)) || halted(one);
/** Her parts with what their connections know and her health does not: what was recorded of one that is being tried is of before that, and of one without a key, or whose key is paused, that it needs somebody. That nobody chose a model is no word on a connection. */
export const besideWays = (parts: HealthPart[], ways: Connection[]): HealthPart[] => parts.map((part) => {
  const way = part.state === "ok" || part.reason === "no_model" ? undefined : ways.find((c) => c.health_part === part.id);
  if (way?.state === "connecting") return { ...part, state: "unknown", reason: null, since: null };
  return part.state === "unavailable" && way && (needs(way.state) || halted(way)) ? { ...part, stand: "needs_you" } : part;
});

/** What a page has to know of who asks and of how she is set up, to tell her connections. */
export type Asking = Pick<ReturnType<typeof useSetup>, "setup" | "error" | "keys" | "everything">;
/** Every connection by its own read. Where that is not theirs (`others`), or this Nora has none yet (`unserved`), it is those that how she is set up names, with neither accounts nor keys (`short`). `may`: whether they are theirs to see at all. */
export function useConnections({ setup, error: fault, keys }: Asking, may = true) {
  const asks = may && keys, { data, error, isFetched, dataUpdatedAt } = useSteadyRead(useQuery({ ...panel.connections, enabled: asks })), without = asks && error instanceof Unserved;
  const others = may && !keys, unserved = without && !!setup, short = !!setup && (others || without);
  const health = useQuery({ ...q.health, enabled: may }).data, now = useNow(), parts = health ? atPresent(health, now) : [];
  const items = (!may ? [] : short ? setup.connections.map((c) => fromSetup(c, without)) : asks ? (data?.payload?.items.map((c) => ({ ...c, state: standing(c) })) ?? []) : []).map((c) => asHealth(c, parts));
  // Where she can't say how she is set up either, that is why there are none, and it may do better.
  return { items, data: short ? { payload: { items, complete: true } } : asks ? data : undefined, error: short || !may ? null : (others || without) && fault ? fault : asks ? error : null, unserved: unserved ? error : null, others, short, isFetched: !asks || isFetched, dataUpdatedAt };
}
