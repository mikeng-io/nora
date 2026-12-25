import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useOffline } from "./online";
import { listen } from "../api/changes";
import { sampled } from "../api/demo";
import { onAnnounce, type Topic } from "../api/sample/state";

/** Which reads each of the sample's own notices makes stale. */
const READS: Record<Topic, string[][]> = {
  threads: [["threads"], ["thread"], ["room-threads"], ["map", "events"], ["offer"], ["graph"]],
  conversation: [["portal-lines"]],
  drafts: [["draft"]],
  offers: [["offer"], ["thread"], ["threads"], ["room-threads"], ["map", "events"], ["graph"]],
  you: [["claims"], ["sessions"], ["clients"], ["proofs"], ["accounts"], ["links"], ["choices"], ["recognition"], ["notified-devices"], ["references"]],
  manage: [["health"], ["managed"], ["installation"]],
  documents: [["documents"], ["files"]],
  positions: [["positions"], ["health"]],
  people: [["people"]],
  pictures: [["pictures"], ["references"]],
  music: [["music"], ["music-songs"]],
  map: [["map", "places"], ["map", "events"], ["threads"], ["thread"], ["graph"]],
};

/** Reads again whatever a change notice makes stale; what is on screen stays until it answers. */
export function useLiveChanges() {
  const client = useQueryClient();
  useEffect(
    () => onAnnounce((topic) => {
      for (const key of READS[topic]) void client.invalidateQueries({ queryKey: key });
      // What somebody calls wrong about them is not there any more, so nothing that was read may stay.
      if (topic === "you") void client.resetQueries({ queryKey: ["graph"] });
    }),
    [client],
  );
  useEffect(() => (sampled ? undefined : listen(client)), [client]);
  // What could not be read while there was no way to Nora is read again when there is.
  const offline = useOffline(), away = useRef(false);
  useEffect(() => { if (offline) away.current = true; else if (away.current) { away.current = false; void client.invalidateQueries(); } }, [offline, client]);
}
