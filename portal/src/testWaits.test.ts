import ts from "typescript";
import { expect, test, vi } from "vitest";

const files = import.meta.glob<string>(["./**/*.test.{ts,tsx}", "./panel/inTest.tsx", "!./testWaits.test.ts"], { query: "?raw", import: "default", eager: true });

/** Where the code of a file has something. */
function having(file: string, text: string, is: (node: ts.Node) => boolean): string[] {
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true), found: string[] = [];
  const look = (node: ts.Node) => {
    if (is(node)) found.push(`${file}:${source.getLineAndCharacterOfPosition(node.getStart()).line + 1}`);
    ts.forEachChild(node, look);
  };
  look(source);
  return found;
}
/** What a call is given after the thing it runs. */
function after({ expression, arguments: given }: ts.CallExpression) {
  const called = expression.getText();
  return given.slice(/\bwaitFor$|^(before|after)(All|Each)$/.test(called) ? 1 : /^(test|it|describe)\b/.test(called) ? 2 : given.length);
}
/** Each wait, test and hook that is given a time of its own: a number after what it runs, or a named limit. */
const own = (file: string, text: string) => having(file, text, (node) =>
  (ts.isPropertyAssignment(node) || ts.isShorthandPropertyAssignment(node)) ? /^(test|hook)?timeout$/i.test(node.name.getText())
    : ts.isCallExpression(node) && (/^(vi\.waitUntil|expect\.poll)$/.test(node.expression.getText()) // these keep a second of their own
      || after(node).some((given) => !ts.isObjectLiteralExpression(given) && !ts.isFunctionLike(given))));
/** Where people are, written into a page by a test itself. */
const placed = (file: string, text: string) => having(file, text, (node) => ts.isCallExpression(node) && /\bset(Query|Queries)Data$/.test(node.expression.getText()) && /\bpositions\b/.test(node.arguments[0]?.getText() ?? ""));

test.each([
  "vi.waitFor(is, { timeout: 4_000 });", "vi.waitFor(is, 5_000);", "vi.waitFor(() => { is(); }, LONG);", "vi.setConfig({ testTimeout: 30_000 });",
  'test("it", async () => {}, 60_000);', 'test("it", { timeout: 9 }, () => {});', 'test.each([1])("it", () => {}, 9);', "beforeAll(() => is(), 30_000);",
  "beforeAll(load, 30_000);", 'test("it", run, 60_000);', "vi.waitFor(is, { timeout });", "vi.waitUntil(is);", "expect.poll(is).toBe(1);",
])("a time of its own is seen in %s", (text) => expect(own("a.ts", text)).toEqual(["a.ts:1"]));

test("no test sets how soon a thing must come", () => {
  expect(own("a.ts", 'test("it", () => vi.waitFor(() => is(), { interval: 5 })); setTimeout(() => {}, 9);')).toEqual([]);
  expect(Object.keys(files).length).toBeGreaterThan(100);
  expect(Object.entries(files).flatMap(([file, text]) => own(file, text))).toEqual([]);
});

test("where people are is put into a page by `positionsIn` alone, for the page reads it anew within seconds", () => {
  for (const text of ['client.setQueryData<A | (() => B)>(["positions"], to);', "c.setQueryData(q.positions.queryKey, to);", "c.setQueryData(['positions'], to);", 'c.setQueriesData({ queryKey: ["positions"] }, to);']) expect(placed("a.ts", text)).toEqual(["a.ts:1"]);
  expect(Object.entries(files).flatMap(([file, text]) => placed(file, text))).toEqual([]);
});

test("a wait outlasts the time it was given", async () => {
  const from = performance.now();
  await vi.waitFor(() => expect(performance.now() - from).toBeGreaterThan(200), { timeout: 20 });
});
