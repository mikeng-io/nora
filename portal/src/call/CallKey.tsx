import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Phone, X } from "lucide-react";
import { lazy, Suspense, useEffect, useRef } from "react";
import { q } from "../api/queries";
import { readNewest } from "../api/newest";
import { t, type MessageKey } from "../i18n";
import { useOffline } from "../shell/online";
import { begin, call, canCall, ended, type End } from "./calling";

/** The page of a call, and all that draws her there, come when one begins. */
const CallPage = lazy(() => import("./CallPage"));

/** Begins a call, beside the box for a message. It is there only for whoever Nora offers one. */
export function CallKey() {
  const offer = useQuery(q.callOffers).data?.payload?.items[0], offline = useOffline(), client = useQueryClient();
  const on = !!call.use(), was = useRef(on), key = useRef<HTMLButtonElement>(null);
  // What was said stands in the conversation as lines, also where no notice told of them.
  useEffect(() => { if (was.current && !on) void readNewest(client); was.current = on; }, [on, client]);
  return (
    <>
      {offer && canCall() && <button ref={key} type="button" className="ib" onClick={() => begin(offer)} disabled={offline || on} aria-label={t("call.begin")} title={t("call.begin")}><Phone className="i" aria-hidden="true" /></button>}
      {on && <Suspense><CallPage back={key} /></Suspense>}
    </>
  );
}

const WHY: Record<Exclude<End, "hung_up">, MessageKey> = {
  quiet: "call.ended.quiet", too_long: "call.ended.tooLong", replaced: "call.ended.replaced", stopped: "call.ended.stopped", unavailable: "call.ended.unavailable", away: "call.ended.away",
};
/** Why the last call ended, where its person did not end it. */
export function CallEnded() {
  const why = ended.use();
  if (!why || why === "hung_up") return null;
  return (
    <div className="ctx speaking">
      <span role="alert">{t(WHY[why])}</span>
      <button type="button" className="ib" onClick={() => ended.set(null)} aria-label={t("call.ended.shut")}><X className="i" aria-hidden="true" /></button>
    </div>
  );
}
