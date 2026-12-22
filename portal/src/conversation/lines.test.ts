import { describe, expect, it } from "vitest";
import type { PortalLine, PortalLines } from "../api/messages";
import type { Read } from "../api/proposed";
import { join, shown } from "./lines";

const line = (id: number): PortalLine => ({ id: `l${id}`, from: "nora", text: "", at: "2026-12-22T10:00:00Z", files: 0, about: null, quote: null, card: null });
const read = (from: number, to: number, before: string | null = `before l${from}`): Read<PortalLines> =>
  ({ outcome: "ok", when: "", payload: { lines: Array.from({ length: to - from + 1 }, (_, i) => line(from + i)), before } });
const ids = (r: Read<PortalLines>) => r.payload!.lines.map((l) => l.id).join(" ");

describe("the lines on screen", () => {
  it("stay when new ones come", () => {
    const joined = join(read(1, 6, null), read(4, 9));
    expect(ids(joined)).toBe("l1 l2 l3 l4 l5 l6 l7 l8 l9");
    expect(joined.payload!.before).toBeNull();
  });

  it("are not joined over a gap nobody has read", () => {
    const joined = join(read(1, 6, null), read(9, 14));
    expect(ids(joined)).toBe("l9 l10 l11 l12 l13 l14");
    expect(joined.payload!.before).toBe("before l9");
  });
});

describe("a message that was sent", () => {
  const sent = [{ id: "l3", sent: 1000 }, { id: "x", sent: 1000 }, { id: "y" }];
  it("goes from the waiting lines once a read shows it", () => expect(shown(sent, read(1, 6).payload!.lines, 1500)).toEqual(["l3"]));
  it("goes when the reads have long moved past it, and one not sent never does", () => expect(shown(sent, [], 60_000)).toEqual(["l3", "x"]));
  it("is known by what the room calls it, which is not what it was sent as", () => expect(shown([{ id: "op", line: "l3", sent: 1000 }, { id: "l4", line: "l9", sent: 1000 }], read(1, 6).payload!.lines, 1500)).toEqual(["op"]));
});
