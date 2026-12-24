// The page that somebody opens comes first. What the frame only has beside it, such as the small map of the menu, is asked for once
// that page has what it shows, so that a dozen reads do not stand before the one that is waited for.
import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { store } from "./store";

/** False from when a person's portal opens until its first page has been read. */
export const calm = store(true);

/** What a read of the frame's own goes with: nothing, once the first page has been read. */
export const useLater = () => (calm.use() ? {} : { enabled: false });

/** How long that is waited for at most, in ms, and how long nothing may be asked for before it has ended: one read may lead to the next. */
const MOST = 1_500, QUIET = 40;

/** Resolves once the first page has what it shows. */
export const calmed = () => new Promise<void>((go) => {
  if (calm.get()) return go();
  const off = calm.subscribe(() => { if (calm.get()) (off(), go()); });
});

/** Says so. Mounted once, with the frame, whose opening made it false. */
export function useCalm() {
  const client = useQueryClient();
  useEffect(() => {
    let quiet: ReturnType<typeof setTimeout> | undefined;
    const end = () => { off(); clearTimeout(most); clearTimeout(quiet); calm.set(true); };
    // What is there already and only asked for again holds nobody up.
    const look = () => { clearTimeout(quiet); if (!client.isFetching({ predicate: ({ state }) => state.data === undefined })) quiet = setTimeout(end, QUIET); };
    const off = client.getQueryCache().subscribe(look), most = setTimeout(end, MOST);
    look();
    return end;
  }, [client]);
}
