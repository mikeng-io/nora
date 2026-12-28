import { useQuery } from "@tanstack/react-query";
import { q } from "../api/queries";
import { useNow } from "../now";
import { useLater } from "../shell/calm";
import { atPresent, faults } from "./vitals";
import { saying } from "./words";

/** What is wrong with Nora in one mark, for whoever is on another page. While all is well, and while nothing is known, there is none. */
export function Lamp() {
  const read = useQuery({ ...q.health, ...useLater() }).data, now = useNow(), parts = read ? atPresent(read, now) : [], worst = faults(parts)[0];
  return worst && parts.some((p) => p.state !== "unknown") ? <i className="lamp" data-state={worst.parts[0]!.state} role="img" aria-label={saying(parts)[0]} /> : null;
}
