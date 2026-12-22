import { useSyncExternalStore } from "react";
import { demo } from "../api/demo";

const watch = (heard: () => void) => {
  addEventListener("online", heard);
  addEventListener("offline", heard);
  return () => (removeEventListener("online", heard), removeEventListener("offline", heard));
};

/** Whether this device has no way to reach Nora, or the sample is pretending so. */
export function useOffline(): boolean {
  const pretended = demo.offline.use();
  return useSyncExternalStore(watch, () => !navigator.onLine) || pretended;
}
