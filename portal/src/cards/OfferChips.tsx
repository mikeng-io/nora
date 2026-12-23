import { useQuery } from "@tanstack/react-query";
import { proposed, type Offer } from "../api/proposed";
import { q } from "../api/queries";
import { t } from "../i18n";
import { nowMs } from "../now";
import { useAct } from "../shell/act";
import { Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";

/** In place of a record: its shape until it is read, that it cannot be read now, or that the reader may not see it. The rest of its card stands. */
export function Missing({ error, answered, what }: { error: unknown; answered: boolean; what: string }) {
  if (error) return <ReadNotice error={error} what={what} />;
  return answered ? <p className="small soft">{t("card.gone")}</p> : <Waiting what={what} many={1} />;
}

/** Whether an offer still takes a pick. */
export const closed = (offer: Offer) => offer.open_until !== null && Date.parse(offer.open_until) <= nowMs();

/** An offer as it stands and the reader's own pick of it; what stands in its place while there is none, and who will see a pick. */
export function useOffer(id: string) {
  const read = useQuery(q.offer(id));
  const { act, busy, failure } = useAct();
  const offer = read.data?.payload;
  const over = !!offer && closed(offer);
  return {
    offer, over, busy, pick: (option: string) => void act(() => proposed.pick(id, option)),
    missing: <Missing error={read.error} answered={!!read.data} what={t("read.options")} />,
    foot: offer && <><p className="small soft">{over ? t("offer.closed") : t("offer.whoSees", { room: offer.room })}</p>{failure}</>,
  };
}

/** An offer's options, and who will see the one that is picked. */
export function OfferChips({ offerId }: { offerId: string }) {
  const { offer, over, busy, missing, foot, pick } = useOffer(offerId);
  if (!offer) return missing;
  return (
    <>
      <div className="quickopts" role="group" aria-label={offer.question}>
        {offer.options.map((o) => (
          <button key={o.id} type="button" className="chip" disabled={over || busy} aria-pressed={offer.mine === o.id} onClick={() => pick(o.id)}>
            {o.label}
          </button>
        ))}
      </div>
      {foot}
    </>
  );
}
