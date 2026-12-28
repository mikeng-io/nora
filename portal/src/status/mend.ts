import { useQuery } from "@tanstack/react-query";
import { panel, type Connection } from "../api/panel";
import { q } from "../api/queries";
import { besideWays, halted, standing, takes } from "../panel/connected";
import { onIt } from "../panel/pages";
import { addressOfWay } from "../panel/wayAddress";
import { s } from "./said";
import { standOf, type HealthPart } from "./vitals";

/** Where a part is let in again, and what is done there. */
export type Mend = { to: string; does: string };
/** What there is to do about one, at its page. */
export const does = (way: Connection) => s(halted(way) ? "goOn" : way.being_tried || way.state === "waiting" ? "finish" : way.state === "no_key" ? "giveKey" : way.way === "paste" && way.asks[0] !== "token" ? "newKey" : "again");
/** Her parts with what is known of their accounts, for whoever may change those, and of one that needs somebody the way to where that is done. To anybody else nothing is offered that they could not do. */
export function useMends(all: HealthPart[]): { parts: HealthPart[]; mend: (part: HealthPart) => Mend | null } {
  const keys = onIt(useQuery(q.places).data?.payload?.items ?? [], "manage_credentials"), read = useQuery({ ...panel.connections, enabled: keys }).data?.payload?.items;
  const ways: Connection[] = keys && read ? read.map((c) => ({ ...c, state: standing(c) })) : [];
  return {
    parts: besideWays(all, ways),
    mend: (part) => {
      const way = standOf(part) === "needs_you" && ways.find((c) => c.health_part === part.id && (takes(c) || halted(c)));
      return way ? { to: addressOfWay(way.id), does: does(way) } : null;
    },
  };
}
