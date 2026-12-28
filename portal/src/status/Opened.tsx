import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { q } from "../api/queries";
import { Below } from "../panel/Below";
import type { Sheet } from "../panel/over";
import { DaysBefore } from "./Status";
import type { HealthPart } from "./vitals";
import { meaning, nameOf } from "./words";

/** One part by itself on a phone, from below: how it is, why, and its days before. It comes by itself, for a sheet needs much, and only whoever looks after something has one. */
export default function Opened({ part, now, sheet, how, again }: { part: HealthPart; now: number; sheet: Sheet; how: ReactNode; again: ReactNode }) {
  const read = useQuery({ ...q.interruptions(part.id), enabled: !!sheet.open }), means = meaning(part);
  return (
    <Below id={part.id} title={nameOf(part)} sheet={sheet}>
      <p>{how}</p>
      {means && <p>{means}</p>}
      {again}
      <DaysBefore part={part} read={read} now={now} />
    </Below>
  );
}
