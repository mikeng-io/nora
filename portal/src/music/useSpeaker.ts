import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { q } from "../api/queries";
import { follow, here, onTold } from "./speaker";

/** Keeps the device that plays in step with the group's music, whatever page is open. */
export function useSpeaker() {
  const client = useQueryClient();
  const music = useQuery({ ...q.music, enabled: here.use() }).data?.payload;
  useEffect(() => onTold((payload) => client.setQueryData(q.music.queryKey, { outcome: "ok", when: new Date().toISOString(), payload })), [client]);
  useEffect(() => { if (music) follow(music); }, [music]);
}
