// Nora's change notices. A notice says that something changed and never what, so the page reads again.
import type { QueryClient } from "@tanstack/react-query";
import { calm, calmed } from "../shell/calm";
import { attempt } from "../shell/store";
import { earlierThan, earlyStream, forgetEarly, type Stream } from "./early";
import { readNewest } from "./newest";
import { CLAIMS, FILES, LINES, listening, live, noticed, READS, ROOMS } from "./noticed";
import { DAYS, STATISTICS } from "./queries";

export { live };

/** An install may serve no notices at all, so a page that is refused soon asks for them only now and then. */
const LONGEST_WAIT = 10 * 60_000;

/** How long one reading of what changed keeps the next of the same waiting, in ms: where a group talks, a notice may come every second. */
const REST = 3_000;
/** Reads again, and once more if something changed meanwhile: were each notice to begin the read anew, it might never end. */
function rereading(client: QueryClient) {
  const going = new Map<string, boolean>();
  return async (queryKey: string[]) => {
    const key = queryKey.join(), busy = going.has(key);
    going.set(key, busy);
    if (busy) return;
    do {
      // A read that is going on already may have been answered before the change. One that nobody watches is not waited for, so counting it would go round without end.
      going.set(key, queryKey !== LINES && client.isFetching({ queryKey, type: "active" }) > 0);
      await (queryKey === LINES ? readNewest(client) : client.invalidateQueries({ queryKey }, { cancelRefetch: false }));
      if (queryKey !== LINES) await new Promise((go) => setTimeout(go, REST));
    } while (going.get(key));
    going.delete(key);
  };
}

/** How long what Nora believes may stay without an answer once something was lost. */
const DOUBT = 2_000;
/** Reads the beliefs again before they go, because somebody's own forgetting sends the same notice and the page they did it on has to stand. */
function doubted(client: QueryClient) {
  const cache = client.getQueryCache();
  client.removeQueries({ queryKey: CLAIMS, type: "inactive" });
  for (const query of cache.findAll({ queryKey: CLAIMS })) {
    const drop = () => void client.resetQueries({ queryKey: query.queryKey, exact: true });
    if (!navigator.onLine || query.state.data === undefined) { drop(); continue; }
    const end = () => { clearTimeout(timer); off(); };
    const timer = setTimeout(() => { end(); drop(); }, DOUBT);
    const off = cache.subscribe((e) => {
      if (e.query !== query || e.type !== "updated") return;
      // What the page itself puts there is no answer of hers.
      if (e.action.type === "success" && !e.action.manual) end();
      else if (e.action.type === "error") { end(); drop(); }
    });
    void client.invalidateQueries({ queryKey: query.queryKey, exact: true });
  }
}

function told(client: QueryClient, again: (queryKey: string[]) => Promise<void>, data: string) {
  const notice = attempt(() => JSON.parse(data) as { contract?: string; collection?: string; kind?: string }, {});
  const named = READS[`${notice.contract}/${notice.collection}`] ?? [];
  // What was asked for before the app was there, and by no part of the page yet, was answered before this.
  forgetEarly();
  // What may no longer be seen goes at once; what only changed stays until the new answer is there.
  if (notice.kind !== "access_changed") for (const queryKey of named) void again(queryKey);
  else {
    // No notice tells that the rooms, the files Nora made, the days of the map or the sums over them are lost, though they go with whatever else was.
    for (const queryKey of [...named, ROOMS, FILES, DAYS, STATISTICS]) if (queryKey !== CLAIMS) void client.resetQueries({ queryKey });
    // Nor what they look after, which may have been taken from them. The page says so itself once it is read again.
    void client.invalidateQueries({ queryKey: ["managed"] });
    // The words it rested on may be gone from the conversation too, which no notice says.
    if (!named.includes(LINES)) void client.invalidateQueries({ queryKey: LINES });
    doubted(client);
  }
}

/** How long the notices may take to begin before what is old is read again without them, in ms. */
const SOON = 2_000;
/** How long what no page shows may be held without a notice that could say it is lost, in ms, and how often that is looked at. */
const UNTOLD = 5 * 60_000, LOOK = 60_000;

/** Listens while the page is looked at. A page that listens again reads again, since it may have missed something. */
export function listen(client: QueryClient): () => void {
  let source: EventSource | null = null, begun = false;
  let again: ReturnType<typeof setTimeout> | undefined, late: ReturnType<typeof setTimeout> | undefined;
  let wait = 1_000;
  const reread = rereading(client);
  /** Has what was answered before the notices began read again: at once, or the first time once the page has what it shows, so that this does not go before it. */
  const missed = async (at: number) => {
    const before = new Set(client.getQueryCache().findAll({ predicate: (query) => noticed(query) && query.state.data !== undefined && query.state.dataUpdatedAt <= at }));
    const first = !begun;
    if (first) { begun = true; if (!calm.get()) await calmed(); }
    void client.invalidateQueries({ predicate: (query) => before.has(query) && query.state.dataUpdatedAt <= at });
    forgetEarly(first ? at : undefined);
    if (!first) return;
    // What was asked for before the app was there is as old as its answer, whenever the page took it, and where it is still being read it is waited for.
    for (const queryKey of earlierThan(at)) {
      const query = client.getQueryCache().find({ queryKey }), again = () => client.invalidateQueries({ queryKey, exact: true });
      if (query && !before.has(query)) void Promise.resolve(query.state.data ?? query.promise).then(again, () => {});
    }
  };
  /** What no page shows is let go of where nobody would have told that it may not be seen any more. */
  const letGo = () => { if (!live.get()) client.removeQueries({ type: "inactive", predicate: (query) => query.gcTime !== Infinity && query.state.dataUpdatedAt < Date.now() - UNTOLD }); };
  const without = () => { clearTimeout(late); late = undefined; void client.refetchQueries({ type: "active", predicate: (query) => noticed(query) && query.state.dataUpdatedAt < Date.now() - SOON }); };
  const open = () => {
    if (source || document.hidden) return;
    const early: Stream | null = earlyStream(), mine = (source = early?.source ?? new EventSource("/v1/changes"));
    const opened = (at: number) => {
      clearTimeout(late);
      late = undefined;
      wait = 1_000;
      letGo();
      live.set(true);
      void missed(at);
    };
    mine.onopen = () => opened(Date.now());
    mine.onmessage = (e: MessageEvent<string>) => told(client, reread, e.data);
    mine.onerror = () => {
      live.set(false);
      // The browser tries again by itself unless it was refused.
      if (mine.readyState !== EventSource.CLOSED) return;
      source = null;
      if (late !== undefined) without();
      again = setTimeout(open, wait);
      wait = Math.min(wait * 2, LONGEST_WAIT);
    };
    if (early && mine.readyState === EventSource.OPEN) opened(early.opened);
    for (const data of early?.told ?? []) told(client, reread, data);
  };
  const close = () => {
    clearTimeout(again);
    clearTimeout(late);
    source?.close();
    source = null;
    live.set(false);
  };
  const look = () => {
    if (document.hidden) return close();
    late = setTimeout(without, SOON);
    open();
  };
  listening.set(true);
  open();
  const looks = setInterval(letGo, LOOK);
  document.addEventListener("visibilitychange", look);
  return () => (document.removeEventListener("visibilitychange", look), clearInterval(looks), listening.set(false), close());
}
