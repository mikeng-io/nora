import { type ReactNode } from "react";
import { proposed, type Managed, type ManageOp, type Place, type Reason } from "../api/proposed";
import { t } from "../i18n";
import { useAct } from "../shell/act";
import { useNames } from "../shell/people";
import { withProof } from "../shell/proof";
import { clock } from "../time";

/** Does some management operations one after another, and stops at the first that is not done. A later one may need what an earlier one made. */
export function useManage() {
  const { act, busy, failure } = useAct();
  const manage = (...ops: (ManageOp | ((before: Managed) => ManageOp))[]) => act(async () => {
    let done: Managed = { outcome: "complete" };
    for (const [i, next] of ops.entries()) {
      const op = typeof next === "function" ? next(done) : next, id = crypto.randomUUID();
      done = await withProof(() => proposed.manage(id, op));
      if (done.outcome !== "complete") return i && done.reason !== "left" ? { outcome: "incomplete" } : done;
    }
    return done;
  });
  return { manage, busy, failure };
}

/** Says what an act will do before it is done, where that is more than it seems. */
export function Sure({ children, go, busy, onGo, onLeave }: { children: ReactNode; go: string; busy: boolean; onGo: () => void; onLeave: () => void }) {
  return (
    <div className="leave swap" role="alert">
      <p className="small">{children}</p>
      <div>
        <button type="button" className="b bad sm" disabled={busy} onClick={onGo}>{go}</button>
        <button type="button" className="b q sm" onClick={onLeave}>{t("manage.leaveIt")}</button>
      </div>
    </div>
  );
}

const nameOf = (places: Place[], id: string) => places.find((p) => p.id === id)?.name ?? t("room.unnamed");

/** Why something is so in a place: who gave it and when, or which room's list it comes from. What lies outside their reach is not named. */
export function useWhy(places: Place[]): (reasons: Reason[], at: string) => string[] {
  const names = useNames();
  return (reasons, at) => [...new Set(reasons.map(({ effect, place, to, source }) => {
    if (source.kind === "list") return source.room ? t("manage.why.list", { room: nameOf(places, source.room) }) : t("manage.why.listOther");
    if (place === null) return t(effect === "allow" ? "manage.why.wider" : "manage.why.widerDeny");
    if (to === "anyone") return t("manage.why.anyone");
    if (!source.by) return t("manage.why.host");
    const above = place === at ? "" : "Above", said = { who: names([source.by]), when: clock(source.at), place: nameOf(places, place) };
    return t(effect === "allow" ? `manage.why.allow${above}` as const : `manage.why.deny${above}` as const, said);
  }))];
}
