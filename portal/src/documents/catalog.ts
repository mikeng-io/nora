// The stored form of a document, version 1: Nora's checker and the old portal read the same file,
// and so does this portal until the old one goes and the file moves here.
export { COMPONENT_NAMES, components, CONTAINERS, MAX_CHILDREN, MAX_DEPTH, parseDocument, type DocumentNode, type DocumentSpec } from "../../../app/src/lib/documents/catalog";
import type { z } from "zod";
import type { components } from "../../../app/src/lib/documents/catalog";

/** What one component of it is given, with its defaults filled in. */
export type Props<N extends keyof typeof components> = z.infer<(typeof components)[N]["props"]>;
