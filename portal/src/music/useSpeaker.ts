import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { music } from "./data";
import { follow, here, onTold } from "./speaker";

/** Keeps the device that plays in step with the group's music, whatever page is open. */
export function useSpeaker() {
  const client = useQueryClient();
  const unit = here.use();
  const list = useQuery({ ...music.list(unit ?? ""), enabled: !!unit }).data?.payload;
  useEffect(() => onTold((payload) => client.setQueryData(music.list(payload.unit).queryKey, { outcome: "ok", when: new Date().toISOString(), payload })), [client]);
  useEffect(() => { if (list) follow(list); }, [list]);
}
