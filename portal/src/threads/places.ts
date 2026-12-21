import { useQuery } from "@tanstack/react-query";
import type { MapPlace } from "../api/proposed";
import { q } from "../api/queries";
import { useWeek } from "../circle/data";

/** Where a thread will happen: the places of its offer, or the place it is planned at. */
export function useThreadPlaces(id: string): MapPlace[] {
  const week = useWeek();
  const extra = useQuery(q.threadExtra(id)).data?.payload;
  const offer = useQuery({ ...q.offer(extra?.offer ?? ""), enabled: !!extra?.offer }).data?.payload;
  const offered = offer?.options.flatMap((o) => o.place ?? []) ?? [];
  if (offered.length) return offered;
  const planned = week?.read.days.flatMap((d) => d.coming).find((e) => e.thread === id)?.places ?? [];
  return planned.flatMap((p) => week?.placeOf(p) ?? []);
}
