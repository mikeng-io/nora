import { expect, test } from "vitest";
import type { LngLat } from "../api/proposed";
import { cameraFor, lies, merc } from "./frame";
import { middleOf } from "./extent";

const [WIDE, HIGH] = [1280, 860];
/** The menu and the panel at the left, the conversation at the right. */
const room = { top: 110, right: 390, bottom: 150, left: 592 };
const points: LngLat[] = [[0.01, 0.01], [0.05, 0.012], [0.03, -0.03]];

test.each([[0, 0], [56, -18]])("at a lean of %i degrees all of them lie inside what is free of the map, and fill it", (pitch, bearing) => {
  const c = cameraFor(points, WIDE, HIGH, room, 16, pitch, bearing), scale = 512 * 2 ** c.zoom, turn = (-bearing * Math.PI) / 180;
  const seen = points.map(merc).map((p) => {
    const [dx, dy] = [(p.x - c.x) * scale, (p.y - c.y) * scale];
    return lies(dx * Math.cos(turn) - dy * Math.sin(turn), dx * Math.sin(turn) + dy * Math.cos(turn), HIGH, pitch);
  });
  const [w, h] = [WIDE - room.left - room.right, HIGH - room.top - room.bottom];
  for (const [x, y] of seen) { expect(Math.abs(x)).toBeLessThan(w / 2 + 1); expect(Math.abs(y)).toBeLessThan(h / 2 + 1); }
  const spread = (k: 0 | 1) => Math.max(...seen.map((p) => p[k])) - Math.min(...seen.map((p) => p[k]));
  expect(Math.max(spread(0) / w, spread(1) / h)).toBeGreaterThan(0.98);
});

test("one point alone is looked at from as near as was asked, and the map opens on the middle of its own area", () => {
  expect(cameraFor([points[0]!], WIDE, HIGH, room, 16, 56, -18)).toMatchObject({ zoom: 16, x: merc(points[0]!).x });
  expect(middleOf([10, 20, 14, 21])).toEqual([12, 20.5]);
});
