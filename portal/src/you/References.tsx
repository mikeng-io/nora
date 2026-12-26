import { queryOptions, useQueries, useQueryClient } from "@tanstack/react-query";
import { ScanFace } from "lucide-react";
import { useState } from "react";
import { api, read, Unserved, type Schemas } from "../api/client";
import { blobUrl } from "../api/pictures";
import { submit } from "../api/submit";
import { t } from "../i18n";
import { useUnits } from "../threads/data";
import { Held } from "../threads/ReadNotice";
import { clock } from "../time";
import { Ask, Rows, useEachHere } from "./parts";
import { Button } from "@portal/ui/button";

export const referencesQuery = (unit: string) => queryOptions({ queryKey: ["references", unit], queryFn: () => read(api.GET("/v1/files/references", { params: { query: { unit } } })) });
const DOOR = "/v1/intake/operations";

/** The pictures Nora learned their face from, for each of their groups, and how to take one away. `off`: that was the last, so Nora recognises them no more. */
export function References({ off }: { off: () => void }) {
  const { units } = useUnits(), reads = useQueries({ queries: units.map((u) => referencesQuery(u.id)) });
  // A Nora without them has nothing to take away either, and nobody misses a line about it.
  if (reads.some((r) => r.error instanceof Unserved)) return null;
  return (
    <section className="learned">
      <h3 tabIndex={-1}>{t("faces.learned")}</h3>
      {units.map((u, i) => (
        <div key={u.id}>
          {units.length > 1 && <p className="small soft">{u.name}</p>}
          <Held read={reads[i]!} what={t("faces.learned")} many={1} none={<p className="small soft">{t("faces.notLearned")}</p>}>{({ items }) => <Learned items={items} off={off} />}</Held>
        </div>
      ))}
    </section>
  );
}

function Learned({ items, off }: { items: Schemas["FaceReferenceItem"][]; off: () => void }) {
  const client = useQueryClient(), { each, under, failure } = useEachHere();
  const [asked, setAsked] = useState<string | null>(null);
  const remove = async (id: string, leaving: () => () => void) => {
    const away = leaving();
    let last = false;
    const done = await each(id, async (person) => {
      const said = await submit(DOOR, person, { kind: "remove_reference", subject: id });
      last = !!(said.payload as Partial<Schemas["FaceOperationItem"]> | undefined)?.turned_off;
      // It has gone already, which is what was asked for.
      return said.reason === "no_such_reference" ? { outcome: "complete" } : said;
    });
    setAsked(null);
    if (done) away();
    if (last) off();
    for (const key of ["references", "recognition", "pictures"]) void client.invalidateQueries({ queryKey: [key] });
  };
  return (
    <>
      {failure}
      <Rows of={items}>{(r, leaving) => {
        const src = r.small && blobUrl(r.small.key);
        return (
          <>
            <div className="row1">
              {src ? <img className="tile" src={src} alt="" loading="lazy" /> : <span className="tile"><ScanFace className="i" aria-hidden="true" /></span>}
              <div><b id={`r-${r.id}`}>{t("faces.postedAt", { time: clock(r.learned_from_at) })}</b>{r.confirmed && <div className="small soft">{t("faces.yourWord")}</div>}</div>
              {asked !== r.id && <Button variant="outline" size="sm" aria-describedby={`r-${r.id}`} disabled={under.has(r.id)} onClick={() => setAsked(r.id)}>{t("you.remove")}</Button>}
            </div>
            {asked === r.id && <Ask note={t("faces.removeNote")} yes={t("faces.removeYes")} no={t("you.keep")} busy={under.has(r.id)} onYes={() => void remove(r.id, leaving)} onNo={() => setAsked(null)} />}
          </>
        );
      }}</Rows>
    </>
  );
}
