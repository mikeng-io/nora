import { expect, test, vi } from "vitest";

const files = import.meta.glob<string>(["./**/*.test.{ts,tsx}", "./panel/inTest.tsx", "!./testWaits.test.ts"], { query: "?raw", import: "default", eager: true });
/** A wait or a whole test that is given a time of its own. */
const OWN = /\btimeout: ?[\d_]+|waitFor\(.*\}, ?[\d_]{4,}\)|^\}, ?[\d_]{4,}\);$/gm;

test("no test sets how soon a thing must come", () => {
  expect("}, 20_000);\nvi.waitFor(is, { timeout: 4_000 });\nvi.waitFor(() => { is(); }, 5_000);".match(OWN)).toHaveLength(3);
  expect(Object.keys(files).length).toBeGreaterThan(100);
  expect(Object.entries(files).flatMap(([file, text]) => (text.match(OWN) ?? []).map((own) => `${file}: ${own}`))).toEqual([]);
});

test("a wait outlasts the time it was given", async () => {
  const from = performance.now();
  await vi.waitFor(() => expect(performance.now() - from).toBeGreaterThan(200), { timeout: 20 });
});
