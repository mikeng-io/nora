// Nora's change notices. A notice says that something changed and never what, so the page reads again.
import type { QueryClient } from "@tanstack/react-query";
import { attempt, store } from "../shell/store";
import { readNewest } from "./newest";
import { DAYS } from "./queries";

const ROOMS = ["rooms"], FILES = ["files"], CLAIMS = ["claims"], LINES = ["portal-lines"];
/** Which reads a notice makes stale, by the contract and collection it names. */
const READS: Record<string, string[][]> = {
  "graph/messages": [LINES],
  // A skill she learned goes with what it was learned from.
  "graph/holdings": [["graph"], CLAIMS, ["skills", "learned"]],
  "graph/threads": [["threads"], ["thread"], ["room-threads"], ["offer"], ["map", "events"]],
  "graph/drafts": [["draft"]],
  "files/documents": [["documents"]],
  "files/exports": [FILES],
  "files/attachments": [["attachments"]],
  "files/media": [["pictures"]],
  "files/references": [["references"]],
  "presence/positions": [["positions"]],
  "presence/places": [["map", "places"]],
  "management/accounts": [["accounts"]],
  "management/links": [["links"]],
  "management/proofs": [["proofs"]],
  "management/identities": [["people"], ["recognition"], ["choices"], ["rooms"], ["room-people"], ["room-threads"]],
  "management/rooms": [["rooms"], ["room-people"], ["room-threads"]],
  "management/notified-devices": [["notified-devices"]],
  "system/health": [["health"]],
  "music/lists": [["music"]],
  "music/songs": [["music-songs"], ["music-loudness"]],
};

/** An install may serve no notices at all, so a page that is refused soon asks for them only now and then. */
const LONGEST_WAIT = 10 * 60_000;

/** Whether notices are coming. While they are not, what must not be missed is asked for at intervals. */
export const live = store(false);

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
  // What may no longer be seen goes at once; what only changed stays until the new answer is there.
  if (notice.kind !== "access_changed") for (const queryKey of named) void again(queryKey);
  else {
    // No notice tells that the rooms, the files Nora made or the days of the map are lost, though they go with whatever else was.
    for (const queryKey of [...named, ROOMS, FILES, DAYS]) if (queryKey !== CLAIMS) void client.resetQueries({ queryKey });
    // Nor what they look after, which may have been taken from them. The page says so itself once it is read again.
    void client.invalidateQueries({ queryKey: ["managed"] });
    // The words it rested on may be gone from the conversation too, which no notice says.
    if (!named.includes(LINES)) void client.invalidateQueries({ queryKey: LINES });
    doubted(client);
  }
}

/** Listens while the page is looked at. A page that listens again reads again, since it may have missed something. */
export function listen(client: QueryClient): () => void {
  let source: EventSource | null = null;
  let again: ReturnType<typeof setTimeout> | undefined;
  let wait = 1_000;
  const reread = rereading(client);
  const open = () => {
    if (source || document.hidden) return;
    const mine = (source = new EventSource("/v1/changes"));
    mine.onopen = () => {
      wait = 1_000;
      live.set(true);
      for (const queryKey of [...Object.values(READS).flat(), ROOMS]) void client.invalidateQueries({ queryKey });
    };
    mine.onmessage = (e: MessageEvent<string>) => told(client, reread, e.data);
    mine.onerror = () => {
      live.set(false);
      // The browser tries again by itself unless it was refused.
      if (mine.readyState !== EventSource.CLOSED) return;
      source = null;
      again = setTimeout(open, wait);
      wait = Math.min(wait * 2, LONGEST_WAIT);
    };
  };
  const close = () => {
    clearTimeout(again);
    source?.close();
    source = null;
    live.set(false);
  };
  const look = () => (document.hidden ? close() : open());
  open();
  document.addEventListener("visibilitychange", look);
  return () => (document.removeEventListener("visibilitychange", look), close());
}
