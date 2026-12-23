import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useLayoutEffect } from "react";
import { q } from "../api/queries";
import { t } from "../i18n";
import { useNow } from "../now";
import { elsewhere } from "../time";
import { setZone, zone } from "../zone";

/** Hands every page once more what it read, so that it tells its times anew where it stands: drawn from nothing, the map and the graph would begin again. */
function tellAnew(client: QueryClient) {
  for (const read of client.getQueryCache().getAll()) {
    const data = read.state.data as unknown;
    // An answer, or the pages of one. What the graph holds is no answer but the thing itself, and follows the zone by itself.
    if (typeof data === "object" && data && ("payload" in data || "pages" in data)) read.setState({ data: { ...data } });
  }
}

/** Takes the zone of the group's days from Nora, and says once on every page where its times are from while this device's own clock shows another. */
export function Clocks() {
  const client = useQueryClient(), named = useQuery(q.installation).data?.payload?.items[0]?.timezone;
  useLayoutEffect(() => { if (named && setZone(named)) tellAnew(client); }, [named, client]);
  zone.use();
  const there = elsewhere(useNow());
  return there && <p className="clocks"><span>{t("time.from", { zone: there })}</span></p>;
}
