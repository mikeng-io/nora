import { nestedToFlat } from "@json-render/core";
import { defineRegistry, JSONUIProvider, Renderer } from "@json-render/react";
import type { Schemas } from "../api/client";
import { t } from "../i18n";
import { catalog } from "../../../app/src/lib/documents/catalog";
import { parseDocument } from "./catalog";
import { parts, Reading } from "./parts";

const { registry } = defineRegistry(catalog, { components: parts as never });

/** Draws a document from its spec. What the catalogue refuses is never drawn, whoever stored it. */
export function DocumentView({ of: d }: { of: Schemas["DocumentDetail"] }) {
  const read = parseDocument(d.spec);
  if (!read.ok) return <p className="note bad" role="alert">{t("document.cannotShow")}</p>;
  return (
    <Reading value={{ id: d.id, blobs: d.blobs }}>
      <JSONUIProvider registry={registry}>
        <Renderer spec={nestedToFlat(read.doc.root as unknown as Record<string, unknown>)} registry={registry} />
      </JSONUIProvider>
    </Reading>
  );
}
