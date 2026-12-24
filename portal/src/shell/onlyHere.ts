// What only this open page knows: were the app loaded again, it would be gone. Whoever has such a thing says so here, so that a
// newer version waits for it (./newer.ts).
import { useEffect } from "react";

const all = new Set<() => boolean>();

/** Has `holds` asked whether there is something to lose. What it gives back ends that. */
export const onlyHere = (holds: () => boolean) => (all.add(holds), () => void all.delete(holds));
export const anyOnlyHere = () => [...all].some((holds) => holds());

/** The same for as long as a part of a page is there and `held`. */
export const useOnlyHere = (held: boolean) => useEffect(() => (held ? onlyHere(() => true) : undefined), [held]);
