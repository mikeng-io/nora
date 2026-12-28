import { expect, onTestFinished, test, vi } from "vitest";
import { answering, button, card, choose, figureOf, main, open, press, sees } from "./inTest";

/** The table that is named so, by what a screen reader hears it called. */
const tableOf = (name: string) => [...main().querySelectorAll("table")].find((t) => t.caption?.textContent === name)!;
const lines = (name: string) => [...tableOf(name).querySelectorAll("tbody tr")];
/** What a row goes by, without what is said beside it. */
const goesBy = (row: Element) => row.querySelector("th :is(a, b)")!.textContent;
const cellsOf = (name: string, table = "By job") => [...lines(table).find((r) => goesBy(r) === name)!.querySelectorAll("td")].map((c) => c.textContent);
const said = () => main().querySelector(".cp-said")?.textContent;

test("what was not told is no zero, and a sum with a model that has no price says that it is not whole", async () => {
  await open("usage", { until: ".dt" });
  const cells = (name: string) => cellsOf(name).slice(1);
  expect(cells("Hearing voice messages")).toEqual(["Not known", "Not known", "Not known", "Not known"]);
  expect(cells("Looking at pictures").at(-1)).toBe("Not known");
  expect(figureOf("Cost at list price").textContent).toContain("Some of it is missing: calls without a price, or whose provider gave no numbers.");
  expect(card("Private rooms").textContent).toContain("once the month is over");
  // Private rooms are one sum a month, in no group.
  await press(button(main(), "Group"));
  await sees(() => expect(lines("By group")).toHaveLength(2));
  expect(tableOf("By group").textContent).not.toContain("rivate");
});

test("a share is of everything, also of what stands together as the others, and what was not told is said", async () => {
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { const page = usage(...of), one = page.items[0]!; return of[1] === "job" ? { ...page, items: Array.from({ length: 9 }, (_, i) => ({ ...one, id: `j${i}`, value: i ? `job-${i}` : "talking", input_tokens: 100, output_tokens: 0, calls_without_tokens: i === 8 ? 5 : 0 })) } : page; } }));
  await open("overview");
  expect([...card("What it went to").querySelectorAll(".cp-shares li")].map((li) => li.textContent)).toEqual(["Answering people11%100", ...[1, 2, 3, 4].map((i) => `job-${i}11%100`), "Others44%400"]);
  expect(card("What it went to").textContent).toContain("5 calls aren't counted: the provider gave no numbers.");
});

test("each job that Nora counts has a word of its own", async () => {
  const { jobName } = await import("./parts");
  for (const job of ["talking", "remembering", "reviewing", "checking", "revising", "reacting", "phrasing", "helping", "browsing", "looking", "watching", "listening", "speaking", "drawing", "filming", "calling", "other"]) expect(jobName(job)).not.toBe(job);
});

test("the numbers at a chart go up in even, round steps", async () => {
  const { steps } = await import("./charts");
  expect([steps(71, false), steps(165, false), steps(2, false), steps(0.75, true), steps(0, false), steps(0, true)]).toEqual([[0, 25, 50, 75], [0, 100, 200], [0, 1, 2], [0, 0.25, 0.5, 0.75], [0, 1], [0]]);
});

test("each line of a chart of costs has a number of its own, however little it was", async () => {
  const { steps } = await import("./charts"), { moneyAt } = await import("./parts"), lines = (most: number, currency = "USD") => steps(most, true).map((n, _, all) => moneyAt(n, currency, all[1]!));
  expect([lines(0.0104), lines(0.0021), lines(0.6), lines(71), lines(3, "JPY")]).toEqual([
    ["US$0.000", "US$0.005", "US$0.010", "US$0.015"], ["US$0.000", "US$0.001", "US$0.002", "US$0.003"], ["US$0.00", "US$0.20", "US$0.40", "US$0.60"], ["US$0.00", "US$25.00", "US$50.00", "US$75.00"], ["JP¥0", "JP¥1", "JP¥2", "JP¥3"],
  ]);
});

test("a chart of days that cost nothing has one line, and it says so in full coins", async () => {
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { const page = usage(...of); return { ...page, items: page.items.map((i) => ({ ...i, calls_without_price: 0, costs: [{ currency: "USD", amount: "0", list_price: false }] })) }; } }));
  const own = Element.prototype.getBoundingClientRect;
  Element.prototype.getBoundingClientRect = () => new DOMRect(0, 0, 600, 280);
  onTestFinished(() => { Element.prototype.getBoundingClientRect = own; });
  await open("usage", { until: ".dt" });
  const drawn = () => card("Each day"), numbers = () => [...drawn().querySelectorAll(".recharts-yAxis-tick-labels text")].map((x) => x.textContent);
  await sees(() => expect([numbers(), drawn().querySelectorAll(".recharts-cartesian-grid line").length]).toEqual([["US$0.00"], 1]));
});

test("what cost less than the smallest coin is not said to have cost nothing", async () => {
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { const page = usage(...of); return { ...page, items: page.items.map((i) => ({ ...i, calls_without_price: 0, costs: [{ currency: "USD", amount: i.value === "talking" ? "0.00035" : "0.005", list_price: true }] })) }; } }));
  await open("usage", { until: ".dt" });
  const cost = (name: string) => cellsOf(name).at(-1);
  expect([cost("Answering people"), cost("Reflecting")]).toEqual([expect.stringMatching(/^under US\$0\.01/), expect.stringMatching(/^US\$0\.01/)]);
});

test("on her first day a cost at another price than the list's is not said to be at that", async () => {
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { const page = usage(...of), last = page.items.filter((i) => i.value).map((i) => i.value!).sort().at(-1); return of[1] !== "day" ? page : { ...page, items: page.items.filter((i) => i.value === last).map((i) => ({ ...i, costs: i.costs.map((c) => ({ ...c, list_price: false })) })) }; } }));
  await open("overview");
  expect([!!figureOf("Cost"), figureOf("Cost").querySelector(".cp-change span")!.textContent]).toEqual([true, "No full day yet"]);
});

test("a cost is said to be at list price only while every price in it is", async () => {
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { const page = usage(...of); return { ...page, items: page.items.map((i, n) => (n ? i : { ...i, costs: i.costs.map((c) => ({ ...c, list_price: false })) })) }; } }));
  await open("usage", { until: ".dt" });
  expect([!!figureOf("Cost"), !!figureOf("Cost at list price")]).toEqual([true, false]);
});

test("a flat plan costs nothing, which is another thing than having no price", async () => {
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { const page = usage(...of); return { ...page, items: page.items.map((i) => ({ ...i, calls_without_price: 0, costs: [{ currency: "USD", amount: "0", list_price: true }] })) }; } }));
  await open("usage", { until: ".dt" });
  expect(figureOf("Cost at list price").querySelector(".cp-figure")!.textContent).toBe("US$0.00");
});

test("a month that was used in private rooms alone tells their sum, and one without any call says that none is on record", async () => {
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { const page = usage(...of), one = page.items[0]!; return { ...page, items: typeof of[0] === "string" && of[0].endsWith("-12") ? [] : [{ ...one, id: "none", value: null, name: null, calls: 210, costs: [{ currency: "USD", amount: "0.5", list_price: false }] }], complete: true }; } }));
  vi.setSystemTime(new Date("2026-12-28T08:00:00Z"));
  await open("usage");
  await sees(() => expect(main().textContent).toContain("No calls are on record for this time."));
  expect(main().querySelector(".cp-dash")).toBeNull();
  await choose("Month", "November 2026");
  await sees(() => expect(main().querySelector(".cp-dash")).not.toBeNull());
  expect(main().textContent).toContain("No group used anything in this time.");
  expect([[...main().querySelectorAll(".cp-dash h2")].map((h) => h.textContent), card("Private rooms").querySelector("tbody")!.textContent, card("Private rooms").querySelector("thead")!.textContent]).toEqual([["Private rooms"], expect.stringContaining("210"), expect.not.stringContaining("list price")]);
});

test("the page begins with what the month cost, against the month before by the same day, and what most of it went to", async () => {
  await open("usage", { until: ".cp-said" });
  expect(said()).toMatch(/^December so far cost US\$\d+\.\d\d\. Until yesterday it was about as much as November by then\. Reflecting took \d+% of it\.$/);
  // It stands above the figures that it is made of.
  expect(main().querySelector(".cp-said")!.compareDocumentPosition(main().querySelector(".cp-figures")!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  await choose("Month", "November 2026");
  await sees(() => expect(said()).toMatch(/^November cost US\$\d+\.\d\d, about as much a day as October\. Reflecting took \d+% of it\.$/));
});

test("a month is held against the one before only where that one was recorded", async () => {
  await answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { const page = usage(...of); return of[0] === "2026-11" ? { ...page, items: [] } : page; } }));
  await open("usage", { until: ".cp-said" });
  expect(said()).toMatch(/^December so far cost US\$\d+\.\d\d\. Reflecting took \d+% of it\.$/);
});

test("how one month stands to the one before is told of days that both have, and not of what can't be compared", async () => {
  const { against } = await import("./used");
  const day = (on: number, amount: string, more: object = {}) => ({ id: `d${on}`, value: `2026-11-${String(on).padStart(2, "0")}`, calls: 100, failed_calls: 0, input_tokens: 1, cached_tokens: 0, output_tokens: 1, calls_without_tokens: 0, calls_without_price: 0, costs: [{ currency: "USD", amount, list_price: true }], ...more }) as never;
  const before = [day(1, "1"), day(2, "1"), day(3, "8")];
  expect(against([day(1, "2"), day(2, "1"), day(3, "1")], before, 3)).toBeCloseTo(0.5);
  expect(against([day(1, "5")], before, null)).toBeCloseTo(-0.5);
  // Recorded only from the third day on, a tenth of the calls without a price, two currencies, and no full day yet.
  expect([against([day(1, "1")], [day(3, "8")], null), against([day(1, "1", { calls_without_price: 10 })], before, null), against([day(1, "1", { costs: [{ currency: "EUR", amount: "1", list_price: true }] })], before, null), against([day(1, "1")], before, 1)]).toEqual([null, null, null, null]);
});

test("of two whole months it is what a day cost that is compared, and no day is held against one that the earlier month never had", async () => {
  const { against } = await import("./used");
  const day = (date: string, amount: string) => ({ id: date, value: date, calls: 100, failed_calls: 0, input_tokens: 1, cached_tokens: 0, output_tokens: 1, calls_without_tokens: 0, calls_without_price: 0, costs: [{ currency: "USD", amount, list_price: true }] }) as never;
  // March took as much a day as February, and by the raw sum a ninth more.
  expect(against([day("2027-03-01", "31")], [day("2027-02-01", "28")], null)).toBeCloseTo(0);
  const march = [day("2027-03-01", "28")], february = [day("2027-02-01", "28")];
  expect([against(march, february, 29), against(march, february, 30), against(march, february, 31)]).toEqual([0, null, null]);
});

/** The sample with a part of every row's calls left out of the cost. */
const unpriced = (share: number) => answering(({ usage }) => ({ usage: (...of: Parameters<typeof usage>) => { const page = usage(...of); return { ...page, items: page.items.map((i) => ({ ...i, calls_without_tokens: 0, calls_without_price: Math.ceil(i.calls * share), costs: share < 1 ? [{ currency: "USD", amount: "0.2", list_price: false }] : [] })) }; } }));

test("where a tenth of the calls or more are left out, the cost is said as the least and no part of it is told", async () => {
  await unpriced(0.2);
  await open("usage", { until: ".cp-said" });
  expect(said()).toMatch(/^December so far cost at least US\$\d+\.\d\d\.$/);
  await choose("Month", "November 2026");
  await sees(() => expect(said()).toMatch(/^November cost at least US\$\d+\.\d\d\.$/));
});

test("where nobody knows any of the cost, nothing is said of it and no part of it is said to be missing", async () => {
  await unpriced(1);
  await open("usage", { until: ".dt" });
  expect([said(), main().textContent!.includes("Some of it is missing"), main().textContent!.includes("Incomplete")]).toEqual([undefined, false, false]);
});

test("what a sum leaves out is said by one word, once in its row, and why is said once", async () => {
  await open("usage", { until: ".dt" });
  const marked = lines("By job").filter((r) => r.querySelector("th")!.textContent!.includes("Incomplete"));
  expect(marked.map(goesBy)).toEqual(["Answering people"]);
  expect(main().textContent).not.toMatch(/some missing|gave no numbers\d|\d gave no numbers/);
  expect([...main().querySelectorAll("p")].filter((p) => p.textContent!.startsWith("Some of it is missing"))).toHaveLength(2);
  expect([figureOf("Cost at list price").textContent!.includes("Incomplete"), figureOf("Tokens").textContent!.includes("Incomplete"), figureOf("Calls").textContent!.includes("Incomplete")]).toEqual([true, true, false]);
});

test("the table is named for what it is split by, and each row is headed by its name", async () => {
  await open("usage", { until: ".dt" });
  const headings = () => [...main().querySelectorAll("h2")].map((h) => h.textContent);
  expect([headings().includes("By job"), headings().includes("Split by"), tableOf("By job").querySelectorAll("thead th[scope=col]").length]).toEqual([true, false, 6]);
  await press(button(main(), "Day"));
  await sees(() => expect([headings().includes("By day"), lines("By day").length, main().querySelector(".dt-pages span")?.textContent]).toEqual([true, 25, expect.stringMatching(/^1 to 25 of \d+$/)]));
});
