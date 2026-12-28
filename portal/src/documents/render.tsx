import { useMemo } from "react";
import { parseBlocks, type Root } from "../blocks/blocks";
import { Drawn } from "../blocks/registry";
import { Preview, Reading, type Blob } from "../blocks/shared";
import { t } from "../i18n";
import { parseDocument } from "./catalog";
import { translate } from "./translate";

/** The blocks of a document, whichever vocabulary it was written in, or null for one that its checker refuses, whoever stored it. */
export function readDocument(spec: unknown): Root | null {
  const stored = parseDocument(spec);
  return parseBlocks(stored.ok ? { blocks: 1, root: translate(stored.doc) } : spec, "document");
}

/** A document's sheet. `brief` is only its beginning, for a list of them. */
export function DocumentView({ id, root, blobs, brief = false }: { id: string; root: Root | null; blobs: Blob[]; brief?: boolean }) {
  const read = useMemo(() => ({ id, blobs }), [id, blobs]);
  const shown = useMemo(() => root && (brief ? { ...root, children: root.children.slice(0, 2) } : root), [root, brief]);
  if (!shown) return <p className="note bad" role="alert">{t("document.cannotShow")}</p>;
  return <Preview value={brief}><Reading value={read}><Drawn of={shown} /></Reading></Preview>;
}
