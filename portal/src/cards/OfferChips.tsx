import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check } from "lucide-react";
import { Unserved } from "../api/client";
import { proposed, type Offer } from "../api/proposed";
import { q } from "../api/queries";
import { t } from "../i18n";
import { nowMs, useNow } from "../now";
import { useAct } from "../shell/act";
import { Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";

/** In place of a record: its shape until it is read, that it cannot be read now, or that the reader may not see it. The rest of its card stands, and Nora's words say what no route gives yet. */
export function Missing({ error, answered, what }: { error: unknown; answered: boolean; what: string }) {
  if (error instanceof Unserved) return null;
  if (error) return <ReadNotice error={error} what={what} />;
  return answered ? <p className="small soft">{t("card.gone")}</p> : <Waiting what={what} many={1} />;
}

/** Whether an offer still takes a pick. */
export const closed = (offer: Offer) => offer.open_until !== null && Date.parse(offer.open_until) <= nowMs();

/** Who will see a pick, and then what was picked and until when that can change. */
function noteOf(offer: Offer): string {
  const mine = offer.options.find((o) => o.id === offer.mine), over = closed(offer);
  if (!mine) return over ? t("offer.closed") : t("offer.whoSees", { room: offer.room });
  if (offer.open_until && !over) return t("offer.picked", { option: mine.label, time: clock(offer.open_until) });
  const picked = t("offer.pickedClosed", { option: mine.label });
  return over ? picked + t("join.sentences") + t("offer.closed") : picked;
}

/** An offer as it stands and the reader's own pick of it; what stands in its place while there is none, and what is to be said of a pick.
    While one is sent the buttons take no other, but keep the keyboard. */
export function useOffer(id: string) {
  const read = useQuery(q.offer(id));
  const client = useQueryClient();
  // It closes by itself while somebody looks.
  useNow();
  const { act, busy, failure } = useAct();
  const offer = read.data?.payload;
  const over = !!offer && closed(offer);
  return {
    offer, over, busy,
    pick: async (option: string) => {
      if (busy) return;
      await act(() => proposed.pick(id, option));
      for (const key of ["offer", "thread", "threads"]) void client.invalidateQueries({ queryKey: [key] });
    },
    missing: <Missing error={read.error} answered={!!read.data} what={t("read.options")} />,
    foot: offer && <><p className="small soft swap" key={offer.mine ?? "none"}>{noteOf(offer)}</p>{failure}</>,
  };
}

/** An offer's options, and what is to be said of the one that is picked. */
export function OfferChips({ offerId }: { offerId: string }) {
  const { offer, over, busy, missing, foot, pick } = useOffer(offerId);
  if (!offer) return missing;
  return (
    <>
      <div className="quickopts" role="group" aria-label={offer.question}>
        {offer.options.map((o) => (
          <button key={o.id} type="button" className="chip" disabled={over} aria-disabled={busy} aria-pressed={offer.mine === o.id} onClick={() => void pick(o.id)}>
            {offer.mine === o.id && <Check className="i" aria-hidden="true" />}
            {o.label}
          </button>
        ))}
      </div>
      {foot}
    </>
  );
}
