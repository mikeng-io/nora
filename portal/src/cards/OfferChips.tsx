import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { Check } from "lucide-react";
import { useRef } from "react";
import { Unserved, type Schemas } from "../api/client";
import type { Act } from "../api/proposed";
import { q } from "../api/queries";
import { settled, submit } from "../api/submit";
import { t, type MessageKey } from "../i18n";
import { nowMs, useNow } from "../now";
import { useAct } from "../shell/act";
import { useNames } from "../shell/people";
import { useRoomName } from "../shell/rooms";
import { useMe } from "../shell/session";
import { Waiting } from "../shell/states";
import { ANSWERS } from "../threads/event";
import { ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";

export type Offer = Schemas["OfferItem"];

/** In place of a record: its shape until it is read, that it cannot be read now, or that the reader may not see it. The rest of its card stands, and Nora's words say what no route gives yet. */
export function Missing({ error, answered, what }: { error: unknown; answered: boolean; what: string }) {
  if (error instanceof Unserved) return null;
  if (error) return <ReadNotice error={error} what={what} />;
  return answered ? <p className="small soft">{t("card.gone")}</p> : <Waiting what={what} many={1} />;
}

/** Nora says no more than that it was denied where the person may not speak in the room it is for. */
export const inRoom = <A extends Act>(done: A): A => (done.outcome === "denied" && !done.reason ? { ...done, reason: "no_speaking" } : done);
const REFUSED: Partial<Record<string, MessageKey>> = {
  no_speaking: "act.noSpeaking", no_such_offer: "offer.gone", not_asked: "offer.notAsked", offer_closed: "offer.tooLate", no_such_option: "offer.noOption",
};

/** Whether it takes a pick of the viewer's now. Nora may not have said yet that its time is over. */
const takes = ({ can_pick, until }: Offer) => can_pick && !(until && Date.parse(until) <= nowMs());
/** Whether it waits on the viewer. */
export const waitsOnMe = (offer: Offer) => takes(offer) && !offer.mine;

/** The question that a thread carries. She no longer names one once it is closed, but one that was the viewer's to answer stays for as long as they look, with what they picked. */
export function useAsked(offer: Offer | null | undefined): Offer | null {
  const last = useRef<Offer | null>(null);
  if (offer && (waitsOnMe(offer) || (offer.kind === "choice" && offer.mine))) last.current = offer;
  return last.current;
}

/** Whether it waits on the viewer, as it was last read by itself. */
export function useWaits(offer: Offer | null): boolean {
  const now = useQuery({ ...q.offer(offer?.id ?? ""), enabled: false }).data?.payload ?? offer;
  return !!now && waitsOnMe(now);
}

/** An option in the reader's words: those of an invitation are always the same, and any other is Nora's own. */
export const optionName = ({ kind }: Pick<Offer, "kind">, { id, label }: Offer["options"][number]) => {
  const answer = kind === "invitation" && ANSWERS.find((a) => a === id);
  return answer ? t(`event.${answer}`) : label ?? t("offer.unsayable");
};

/** Who will see a pick, and then what was picked and until when that can change; or why none is taken. */
function noteOf(offer: Offer, me: string | undefined, names: ReturnType<typeof useNames>, roomName: ReturnType<typeof useRoomName>): string {
  const mine = offer.options.find((o) => o.id === offer.mine), room = roomName(offer.room), open = takes(offer);
  if (open && offer.kind === "invitation") return t("event.whoSees", { room });
  if (open && !mine) return t("offer.whoSees", { room });
  if (open) return offer.until ? t("offer.picked", { option: optionName(offer, mine!), time: clock(offer.until) }) : t("offer.pickedOpen", { option: optionName(offer, mine!) });
  const asked = offer.people.some((p) => p.id === me);
  const why = offer.state === "replaced" ? t("offer.replaced") : offer.state === "closed" || offer.can_pick ? t("offer.closed")
    : asked ? t("offer.notNow", { room: roomName(offer.room, true) }) : offer.people.length ? t("offer.others", { names: names(offer.people, true) }) : t("offer.notAsked");
  return mine ? t("offer.pickedClosed", { option: optionName(offer, mine) }) + t("join.sentences") + why : why;
}

const again = (client: QueryClient) => { for (const queryKey of [["offer"], ["thread"], ["threads"], ["room-threads"], ["map", "events"]]) void client.invalidateQueries({ queryKey }); };

/** An offer as it stands and the reader's own pick of it; what stands in its place while there is none, and what is to be said of a pick.
    While one is sent the buttons take no other, but keep the keyboard. `given` is shown until it is read by itself. */
export function useOffer(id: string, given?: Offer) {
  const known: Schemas["offers.item"] | undefined = given && { outcome: "ok", when: "", from: { source: "graph.threads", complete: true }, scope: null, trace: null, payload: given };
  const read = useQuery({ ...q.offer(id), initialData: known, initialDataUpdatedAt: 0 });
  const client = useQueryClient();
  // It closes by itself while somebody looks.
  useNow();
  const { act, busy, failure } = useAct(REFUSED);
  const me = useMe()?.person.id, names = useNames(), roomName = useRoomName();
  const offer = read.data?.payload, over = !!offer && !takes(offer), note = offer && noteOf(offer, me, names, roomName);
  return {
    offer, over, busy,
    pick: async (option: string) => {
      if (busy) return;
      await act(async (person) => {
        const done = inRoom(await submit("/v1/intake/operations", person, { kind: "pick", subject: id, option }));
        // This one stands now, so another that got no answer earlier is meant anew when it is picked again.
        if (done.outcome === "complete") for (const o of offer?.options ?? []) if (o.id !== option) settled("/v1/intake/operations", person, { kind: "pick", subject: id, option: o.id });
        return done;
      });
      again(client);
    },
    missing: <Missing error={read.error} answered={!!read.data} what={t("read.options")} />,
    foot: offer && <>
      <p className="small soft swap" key={(offer.mine ?? "none") + offer.state}>{note}</p>{failure}
      {offer.state === "replaced" && offer.replacement && <Newer id={offer.replacement} />}
    </>,
  };
}

/** The question that took another one's place. */
function Newer({ id }: { id: string }) {
  const question = useQuery(q.offer(id)).data?.payload?.question;
  return <>{question && <b>{question}</b>}<OfferChips id={id} /></>;
}

/** An offer's options, and what is to be said of the one that is picked. */
export function OfferChips({ id, given }: { id: string; given?: Offer }) {
  const { offer, over, busy, missing, foot, pick } = useOffer(id, given);
  if (!offer) return missing;
  return (
    <>
      <div className="quickopts" role="group" aria-label={offer.kind === "invitation" ? t("event.areYou") : offer.question ?? t("offer.question")}>
        {offer.options.map((o) => (
          <button key={o.id} type="button" className="chip" disabled={over} aria-disabled={busy} aria-pressed={offer.mine === o.id} onClick={() => void pick(o.id)}>
            {offer.mine === o.id && <Check className="i" aria-hidden="true" />}
            {optionName(offer, o)}
          </button>
        ))}
      </div>
      {foot}
    </>
  );
}
