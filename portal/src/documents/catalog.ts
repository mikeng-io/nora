// The one definition of what a document may hold: Nora's checker and the old portal read the same
// file, and so does this one until the old portal goes and the file moves here.
export { components, CONTAINERS, MAX_CHILDREN, MERMAID_PLAIN, parseDocument, type DocumentNode } from "../../../app/src/lib/documents/catalog";
import type { z } from "zod";
import type { components } from "../../../app/src/lib/documents/catalog";

/** What one component is given, with its defaults filled in. */
export type Props<N extends keyof typeof components> = z.infer<(typeof components)[N]["props"]>;
