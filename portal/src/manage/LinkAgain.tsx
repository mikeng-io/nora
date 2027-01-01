import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Button } from "@portal/ui/button";
import { acted, api, read, SignedOut, type Schemas } from "../api/client";
import { panel } from "../api/panel";
import type { Act } from "../api/types";
import { q } from "../api/queries";
import { t } from "../i18n";
import { useOnlyHere } from "../shell/onlyHere";
import { withProof } from "../shell/proof";
import { askAgain } from "../shell/session";
import { useActHere } from "../you/keyboard";
import { makeKey, openCode } from "./sealed";

type Item = Schemas["RelinkItem"];
type State = NonNullable<Item["state"] | Item["reason"]> | "linked";
type Asked = { id: string; own: CryptoKey };
/** Where it stands. `away`: Nora did not answer the last look, so a code from before is not shown any more. */
type Seen = { state: State; rows?: string[]; away?: boolean };
const LOOK_MS = 2_000, open = (state: State) => state === "asked" || state === "showing" || state === "joining";

/** Asks for the code in this person's name. Nora answers that it waits, which is all that is wanted of her here. */
async function ask(id: string, key: string, person: string): Promise<Act> {
  const call = api.POST("/v1/management/operations", { params: { header: { "Nora-Person": person } }, body: { id, kind: "relink", subject: "whatsapp", key } });
  return (await call).data?.outcome === "pending" ? { outcome: "complete" } : acted(call as Parameters<typeof acted>[0]);
}

/** Links WhatsApp with a code that only this page can open. It is held here alone, and Nora ends it soon after the page stops asking. `out`: it can be linked now. `first`: no phone was linked before, and what its button then says. */
export function LinkAgain({ out, first }: { out: boolean; first?: string | undefined }) {
  const { act, busy, failure } = useActHere(), client = useQueryClient();
  const [asked, setAsked] = useState<Asked | null>(null);
  const [seen, setSeen] = useState<Seen>({ state: "asked" });
  useEffect(() => {
    if (!asked) return;
    let on = true, next: ReturnType<typeof setTimeout> | undefined;
    const look = async () => {
      const now = await read(api.GET("/v1/management/operations/{id}", { params: { path: { id: asked.id } } })).then(async ({ payload }): Promise<Seen> => {
        const item = payload as Item | null, sealed = item?.sealed;
        const state = item?.outcome === "complete" ? "linked" : (item?.state ?? item?.reason ?? "closed");
        return { state, ...(sealed && { rows: await openCode(sealed, asked.own, asked.id) }) };
      }).catch((e): Seen => {
        if (e instanceof SignedOut) askAgain();
        return { state: "asked", away: true };
      });
      if (!on) return;
      setSeen(now);
      if (open(now.state)) next = setTimeout(() => void look(), LOOK_MS);
      else for (const { queryKey } of [q.setup, panel.connections]) void client.invalidateQueries({ queryKey });
    };
    void look();
    return () => { on = false; clearTimeout(next); };
  }, [asked, client]);

  // The key to the code is held by this page alone, so nothing may load it anew meanwhile.
  useOnlyHere(!!asked && open(seen.state));
  const begin = () => act(async (person) => {
    const id = crypto.randomUUID(), { own, key } = await makeKey(), done = await withProof(() => ask(id, key, person));
    if (done.outcome === "complete") { setSeen({ state: "asked" }); setAsked({ id, own }); }
    return done;
  });
  if (!out && (!asked || !open(seen.state))) return null;
  const going = !!asked && open(seen.state), { state, rows, away } = seen;
  return (
    <div className="again">
      {asked && (
        <div className="adding swap">
          {rows && <Code rows={rows} label={t("manage.link.picture")} />}
          <p className="small" role="status">{t(away ? "manage.link.away" : state === "linked" && first ? "manage.link.linkedFirst" : `manage.link.${state}`)}</p>
        </div>
      )}
      {failure}
      {going ? <Button variant="ghost" onClick={() => setAsked(null)}>{t("manage.link.stop")}</Button>
        : state !== "linked" && state !== "no_number" && <Button disabled={busy} onClick={() => void begin()}>{asked ? t("manage.link.anew") : (first ?? t("manage.link.go"))}</Button>}
    </div>
  );
}

/** The code as a picture, dark on white in every look, with the clear edge that a camera wants. */
export function Code({ rows, label }: { rows: string[]; label: string }) {
  const size = rows.length + 8, dark = rows.map((row, y) => [...row].map((on, x) => (on === "1" ? `M${x + 4} ${y + 4}h1v1h-1z` : "")).join("")).join("");
  return <svg className="qr" viewBox={`0 0 ${size} ${size}`} shapeRendering="crispEdges" role="img" aria-label={label}><path d={dark} fill="#000" /></svg>;
}
