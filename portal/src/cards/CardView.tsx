import { useMemo } from "react";
import { parseBlocks } from "../blocks/blocks";
import { Drawn } from "../blocks/registry";
import { Reading, type Blob } from "../blocks/shared";

/** The part of Nora's message a person can use. One the checker refuses is left out; her words say it all. */
export function CardView({ spec, blobs }: { spec: unknown; blobs: Blob[] }) {
  const card = useMemo(() => parseBlocks(spec, "card"), [spec]);
  const read = useMemo(() => ({ id: null, blobs }), [blobs]);
  return card && <Reading value={read}><Drawn of={card} /></Reading>;
}
