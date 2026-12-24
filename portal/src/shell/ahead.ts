// What a page needs is asked for as soon as somebody is on their way to it: when a hand rests on the way there, or as it is taken,
// beside the page's code instead of after it. The page asks for the same and finds it going, or there.
import type { QueryClient } from "@tanstack/react-query";
import { q } from "../api/queries";
import { dateOf } from "../circle/moment";
import { music } from "../music/data";
import { here } from "../music/speaker";
import { allThreads, threadQuery, threadsQuery, unitsOf } from "../threads/data";
import { group } from "../threads/group";
import { session } from "./session";
import { store } from "./store";

/** What the one who is signed in has read, while their portal is open. */
export const opened = store<QueryClient | null>(null);

/** Asks without anybody waiting for it: what cannot be read is told by the page itself. */
function ahead(ask: (client: QueryClient) => unknown) {
  const client = opened.get();
  if (client) ask(client);
}
/** The same for what is read of a group, once it is known which they are in. */
const aheadIn = (ask: (client: QueryClient, units: string[]) => unknown) =>
  ahead((client) => void client.fetchQuery(q.rooms).then(({ payload }) => ask(client, unitsOf(payload?.items ?? []).map((u) => u.id)), () => {}));

const day = () => dateOf(0);
/** What the reads of each place are. Whatever is there already and still true is not asked for again. */
export const toThreads = (unit?: string) => {
  ahead((c) => void c.prefetchQuery(q.drafts));
  aheadIn((c, units) => { const shown = [unit, group.get()].find((u) => u && units.includes(u)) ?? units[0]; if (shown) void c.prefetchInfiniteQuery(threadsQuery(shown)); });
};
export const toThread = (id: string) => ahead((c) => void c.prefetchQuery(threadQuery(id)));
export const toCircle = () => ahead((c) => {
  void c.prefetchQuery(q.stays(day()));
  void c.prefetchQuery(q.trips(day()));
  void c.prefetchQuery(q.together(day()));
  void c.prefetchQuery(q.mapPlaces);
  void c.prefetchQuery(q.mapEvents);
});
export const toPerson = (id: string) => {
  ahead((c) => { void c.prefetchQuery(q.person(id)); void c.prefetchQuery(id === session.get().person ? q.rooms : q.roomsWith(id)); });
  aheadIn((c, units) => units.forEach((u) => void c.prefetchQuery(allThreads(u))));
};
export const toRoom = (id: string) => ahead((c) => {
  void c.prefetchQuery(q.room(id));
  void c.prefetchQuery(q.roomPeople(id));
  void c.prefetchQuery(q.documentsOf(id));
  void c.prefetchQuery(q.filesOf(id));
  const unit = c.getQueryData(q.rooms.queryKey)?.payload?.items.find((r) => r.id === id)?.unit;
  if (unit) { void c.prefetchQuery(q.roomThreads(unit, id)); void c.prefetchInfiniteQuery(q.attachments(unit, id)); }
});
export const toNora = () => {
  ahead((c) => { void c.prefetchQuery(q.tools); void c.prefetchQuery(q.skills()); });
  aheadIn((c, units) => units.forEach((u) => { void c.prefetchQuery(q.skills(u)); void c.prefetchQuery(allThreads(u)); }));
};
export const toMusic = (unit?: string) => aheadIn((c, units) => {
  const shown = [unit, here.get(), group.get()].find((u) => u && units.includes(u)) ?? units[0];
  if (shown) { void c.prefetchQuery(music.list(shown)); void c.prefetchInfiniteQuery(music.played(shown)); }
});
export const toDocuments = (tab?: "files" | "archived", room?: string) => ahead((c) => {
  if (tab === "files") void c.prefetchQuery(room ? q.filesOf(room) : q.files);
  else void c.prefetchQuery(room ? q.documentsOf(room, tab === "archived" ? "archived" : "active") : tab === "archived" ? q.archived : q.documents);
});
export const toDocument = (id: string) => ahead((c) => { void c.prefetchQuery(q.document(id)); if (id.length > 12) void c.prefetchQuery(q.revisions(id)); });
export const toFile = (id: string, sent = false) => ahead((c) => void (sent ? c.prefetchQuery(q.attachment(id)) : c.prefetchQuery(q.file(id))));
export const toYou = () => aheadIn((c, units) => units.forEach((u) => void c.prefetchQuery(q.claims(u))));
export const toManage = () => ahead((c) => void c.prefetchQuery(q.places));
export const toStatus = () => ahead((c) => { void c.prefetchQuery(q.health); void c.prefetchQuery(q.places); });
