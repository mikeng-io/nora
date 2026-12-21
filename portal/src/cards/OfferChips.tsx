import { useQuery } from "@tanstack/react-query";
import { proposed } from "../api/proposed";
import { q } from "../api/queries";
import { t } from "../i18n";
import { nowMs } from "../now";

/** A record the reader may not see, or that is gone; the rest of its card stands. */
export const Gone = () => <p className="small soft">{t("card.gone")}</p>;

/** An offer's options, and who will see the one that is picked. */
export function OfferChips({ offerId, note = false }: { offerId: string; note?: boolean }) {
  const read = useQuery(q.offer(offerId)).data;
  const offer = read?.payload;
  if (!offer) return read && note ? <Gone /> : null;
  const closed = offer.open_until !== null && Date.parse(offer.open_until) <= nowMs();
  return (
    <>
      <div className="quickopts" role="group" aria-label={offer.question}>
        {offer.options.map((o) => (
          <button key={o.id} type="button" className="chip" disabled={closed} aria-pressed={offer.mine === o.id} onClick={() => void proposed.pick(offer.id, o.id)}>
            {o.label}
          </button>
        ))}
      </div>
      {note && <p className="small soft">{closed ? t("offer.closed") : t("offer.whoSees", { room: offer.room })}</p>}
    </>
  );
}
