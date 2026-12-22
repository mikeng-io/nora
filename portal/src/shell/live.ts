import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { useOffline } from "./online";
import { onAnnounce, type Topic } from "../api/sample/state";

/** Which reads each change notice makes stale. A notice says that something changed, never what. */
const READS: Record<Topic, string[][]> = {
  threads: [["threads"], ["thread"], ["thread-extra"]],
  conversation: [["portal-lines"], ["progress"], ["draft"]],
  offers: [["offer"], ["thread"], ["threads"]],
  you: [["claims"], ["sessions"], ["clients"], ["passkeys"], ["choices"]],
  manage: [["health"], ["grants"]],
  documents: [["documents"], ["files"]],
  positions: [["positions"]],
  people: [["looks"]],
  map: [["map-week"], ["threads"], ["thread"], ["thread-extra"]],
};

/** Reads again whatever a change notice makes stale; what is on screen stays until it answers. */
export function useLiveChanges() {
  const client = useQueryClient();
  useEffect(
    () => onAnnounce((topic) => {
      for (const key of READS[topic]) void client.invalidateQueries({ queryKey: key });
    }),
    [client],
  );
  // What could not be read while there was no way to Nora is read again when there is.
  const offline = useOffline();
  useEffect(() => { if (!offline) void client.invalidateQueries(); }, [offline, client]);
}
