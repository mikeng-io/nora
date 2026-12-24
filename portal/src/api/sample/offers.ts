// The questions that the sample's Nora put to people, with what each of them picked while the page is open.
import type { Schemas } from "../client";
import { at, people, roomRef, rooms } from "./common";
import { announce, sampleState } from "./state";
import { now as clockNow } from "../../now";

type Asked = Omit<Schemas["OfferItem"], "state" | "can_pick" | "mine" | "options"> & { thread: string; options: [id: string, label: string][] };
const { you, theo, mei, ravi } = people, all = Object.values(people);
const COMES: Asked["options"] = [["going", "going"], ["maybe", "maybe"], ["no", "no"]];
const comes = (thread: string, asked: Asked["people"], room: { id: string; name: string } = rooms.hikers): Asked => ({ id: `offer-${thread}`, thread, intention: thread.replace("thread-", "row-"), kind: "invitation", question: "Who comes?", people: asked, room: roomRef(room), until: null, replacement: null, options: COMES });

const offers = (now: Date): Asked[] => [
  { id: "offer-dinner", thread: "thread-dinner", intention: "row-dinner", kind: "choice", question: "Which place?", people: all, room: roomRef(rooms.hikers), until: at(0, 20, 0, now), replacement: null, options: [["harbour", "Harbour Lane"], ["kiln", "Kiln Street"]] },
  comes("thread-football", [theo, ravi, you, mei]),
  comes("thread-print", [mei, you, theo]),
  ...sampleState.events.filter((e) => e.invited.length).map((e) => comes(e.thread, all.filter((p) => e.invited.includes(p.id)), Object.values(rooms).find((r) => r.id === e.room))),
];

const shown = ({ thread: _, options, ...offer }: Asked, now: Date): Schemas["OfferItem"] => {
  const picked = (person: string) => sampleState.picks.get(`${offer.id}/${person}`), open = !offer.until || Date.parse(offer.until) > now.getTime();
  return {
    ...offer, state: open ? "open" : "closed", can_pick: open && offer.people.some((p) => p.id === you.id), mine: picked(you.id) ?? null,
    options: options.map(([id, label]) => ({ id, label, people: offer.people.filter((p) => picked(p.id) === id) })),
  };
};
export const offerItem = (id: string, now = clockNow()) => { const found = offers(now).find((o) => o.id === id); return found ? shown(found, now) : null; };
/** The open question of a thread. */
export const offerOn = (thread: string, now: Date) => { const found = offers(now).find((o) => o.thread === thread), offer = found && shown(found, now); return offer?.state === "open" ? offer : null; };

/** Takes a pick, or says why it is none. */
export function pickOffer(id: string, option: string): Schemas["PickOperationItem"]["reason"] {
  const offer = offerItem(id);
  if (!offer) return "no_such_offer";
  if (!offer.can_pick) return offer.state === "open" ? "not_asked" : "offer_closed";
  if (!offer.options.some((o) => o.id === option)) return "no_such_option";
  sampleState.picks.set(`${id}/${you.id}`, option);
  announce("offers");
  return null;
}
