import { useQueries, useQuery } from "@tanstack/react-query";
import { Link, useRouter } from "@tanstack/react-router";
import { useEffect, useRef } from "react";
import { api, read } from "../api/client";
import { q } from "../api/queries";
import { t } from "../i18n";
import { Waiting } from "../shell/states";
import { unitsOf } from "../threads/data";
import { ReadNotice } from "../threads/ReadNotice";
import { Tile } from "./Tile";

/** The picture that was opened from a strip and the page of the history it was opened on, so that whoever comes back goes on from there. */
let opened: [id: string, on: string | undefined] | null = null;

/** The newest few pictures, of everybody or of one person, and the way to all of them. Where there are none nothing is said. */
export function Strip({ person }: { person?: string }) {
  const units = unitsOf(useQuery(q.rooms).data?.payload?.items ?? []);
  const reads = useQueries({ queries: units.map(({ id: unit }) => ({ queryKey: ["pictures", unit, person ?? "", "newest"], queryFn: () => read(api.GET("/v1/files/media", { params: { query: { unit, limit: 4, ...(person && { person }) } } })) })) });
  const all = reads.flatMap((r, n) => (r.data?.payload?.items ?? []).map((item) => ({ item, unit: units[n]!.id }))).sort((a, b) => Date.parse(b.item.shared_at) - Date.parse(a.item.shared_at)).slice(0, 4);
  const on = useRouter().history.location.state.__TSR_key, row = useRef<HTMLUListElement>(null), again = opened && opened[1] === on ? all.findIndex(({ item }) => item.id === opened![0]) : -1;
  useEffect(() => { if (again < 0) return; opened = null; row.current?.querySelectorAll("a")[again]?.focus(); }, [again]);
  if (!all.length) return reads.some((r) => r.isPending) ? <Waiting what={t("pictures.title")} many={1} /> : <ReadNotice error={reads.find((r) => r.error)?.error} what={t("pictures.title")} />;
  const search = (unit: string) => ({ ...(units.length > 1 && { unit }), ...(person && { person }) });
  return (
    <section className="blk">
      <h2>{t("pictures.title")}</h2>
      <ul ref={row} className="wall strip">{all.map(({ item, unit }) => <Tile key={item.id} small item={item} search={search(unit)} take={(id) => { opened = [id, on]; }} />)}</ul>
      <Link className="b sm" to="/pictures" search={search(all[0]!.unit)} viewTransition>{t("pictures.all")}</Link>
    </section>
  );
}
