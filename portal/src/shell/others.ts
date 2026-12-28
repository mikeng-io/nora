import { useQuery } from "@tanstack/react-query";
import type { Instance } from "../api/panel";
import { q } from "../api/queries";
import { useLater } from "./calm";
import { secure } from "./secure";

const NONE: Instance[] = [];
/** The other agents that run where this one does, for whoever manages something of the whole of it. Nobody else is told that there is one, and nobody is led to an address that a browser should not open. */
export function useOthers(): Instance[] {
  const may = useQuery({ ...q.places, ...useLater() }).data?.payload?.items.some((x) => x.kind === "instance" && x.actions.length > 0) ?? false, { data } = useQuery({ ...q.others, enabled: may });
  return may ? (data?.payload?.items.filter((x) => secure(x.url)) ?? NONE) : NONE;
}
