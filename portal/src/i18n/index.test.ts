import { afterEach, beforeAll, expect, test, vi } from "vitest";
import { cityStyle } from "../map/paper";
import { age, clock, writtenDay } from "../time";
import { inLanguage, language, LANGUAGES, learn, listed, parts, setLanguage, spoken, t, tn, type Language, type MessageKey } from ".";
import { en } from "./en";
import { hans } from "./zh-Hans";
import { hant } from "./zh-Hant";

beforeAll(async () => { await learn("zh-Hant-HK"); await learn("zh-Hans"); });
afterEach(() => setLanguage("en"));
const blanks = (text: string) => [...new Set(text.match(/\{\w+\}/g))].sort();

test.each([["Traditional", hant], ["Simplified", hans]])("every %s message has the blanks its English one has, and words", (_, words) => {
  for (const [key, text] of Object.entries(words)) {
    expect([key, blanks(text)]).toEqual([key, blanks(en[key as MessageKey])]);
    if (!key.startsWith("join.")) expect(text.trim()).not.toBe("");
  }
});

/** Every character of an old encoding, made for one script alone, between these first bytes. */
function script(encoding: string, first: number, last: number): Set<string> {
  const decoder = new TextDecoder(encoding), all = new Set<string>();
  for (let a = first; a <= last; a++) for (let b = encoding === "big5" ? 0x40 : 0xa1; b <= 0xfe; b++) all.add(decoder.decode(new Uint8Array([a, b])));
  return all;
}

test.each([
  // Hong Kong's own are not in the encoding, which was made in Taiwan.
  ["Traditional", hant, script("big5", 0xa4, 0xf9), "着枱脷"],
  ["Simplified", hans, script("gbk", 0xb0, 0xf7), ""],
])("the %s catalogue is written in its own script alone", (_, words, known, besides) => {
  const used = new Set(Object.values(words).join("").match(/\p{Script=Han}/gu));
  expect([...used].filter((c) => !known.has(c) && !besides.includes(c))).toEqual([]);
});

test("the device's own language decides until one is chosen", () => {
  expect([["zh-HK"], ["zh-TW"], ["yue"], ["zh-CN"], ["zh"], ["zh-Hans-HK"], ["fr", "zh-HK", "en"], ["fr"], ["not a tag", "en-GB"], []].map(spoken))
    .toEqual(["zh-Hant-HK", "zh-Hant-HK", "zh-Hant-HK", "zh-Hans", "zh-Hans", "zh-Hans", "zh-Hant-HK", "en", "en", "en"]);
});

test("a language chosen on another open page is taken up", () => {
  localStorage.setItem("nora.language", "zh-Hans");
  dispatchEvent(new StorageEvent("storage", { key: "nora.language" }));
  expect([language.get(), document.documentElement.lang]).toEqual(["zh-Hans", "zh-Hans"]);
});

test("words, counts, times and lists follow the language chosen, and the page says which it is", () => {
  const now = new Date(2026, 11, 22, 19, 5), then = new Date(2026, 11, 21, 9, 0).toISOString();
  const said = (l: Language) => {
    setLanguage(l);
    return [document.documentElement.lang, t("nav.threads"), tn("length.hours", 1), clock(then, now), age(then, now), age(now.toISOString(), now), listed(["A", "B"]), parts(["A", null, "B"])];
  };
  expect(said("en")).toEqual(["en", "Threads", "1 hour", "Mon 09:00", "yesterday", "just now", "A, B", "A, B"]);
  expect(said("zh-Hant-HK")).toEqual(["zh-Hant-HK", "事情", "1小時", "週一 09:00", "昨日", "剛剛", "A、B", "A，B"]);
  expect(said("zh-Hans")).toEqual(["zh-Hans", "事情", "1小时", "周一 09:00", "昨天", "刚刚", "A、B", "A，B"]);
  expect(localStorage.getItem("nora.language")).toBe("zh-Hans");
});

test("a written date is read in the reader's words, with its year unless it is this one", () => {
  const now = new Date(2026, 11, 22);
  const said = (l: Language) => { setLanguage(l); return [writtenDay("2026-12-27", true, now), writtenDay("2027-03-14", false, now)]; };
  expect(said("en")).toEqual(["Sunday 27 December", "14 March 2027"]);
  expect(said("zh-Hant-HK")).toEqual(["12月27日星期日", "2027年3月14日"]);
  expect(said("zh-Hans")).toEqual(["12月27日星期日", "2027年3月14日"]);
  // No calendar has these, so nobody is told another day.
  expect(["2027-02-31", "2027-13-01"].map((d) => writtenDay(d, false, now))).toEqual(["2027-02-31", "2027-13-01"]);
});

test("the map names a place in the reader's language first and the other one beneath", () => {
  const order = (l: Language) => {
    setLanguage(l);
    const { layers } = cityStyle({ dark: false, words: true, reach: [0, 0, 1, 1] });
    return JSON.stringify(layers.find((x) => x.id === "places")).match(/name:[\w-]+/g);
  };
  expect((["en", "zh-Hant-HK", "zh-Hans"] as const).map(order)).toEqual([["name:en", "name:zh-Hant"], ["name:zh-Hant", "name:en"], ["name:zh-Hans", "name:en"]]);
});

test("what writes for a language is made once for each", () => {
  let made = 0;
  const writer = inLanguage((l) => (made++, l));
  for (const l of [...Object.keys(LANGUAGES), ...Object.keys(LANGUAGES)] as Language[]) { language.set(l); expect(writer()).toBe(l); }
  expect(made).toBe(3);
});

test("status.means.sign_in refers to the web app in every language", () => {
  expect(en["status.means.sign_in"]).toContain("the web app");
  expect(en["status.means.sign_in"]).not.toMatch(/portal/i);
  expect(hant["status.means.sign_in"]).toContain("網頁版");
  expect(hant["status.means.sign_in"]).not.toContain("網站");
  expect(hans["status.means.sign_in"]).toContain("网页版");
  expect(hans["status.means.sign_in"]).not.toContain("网站");
});

test("the page goes on in its language until the words of the next one are here, and of two that were chosen the last one counts", async () => {
  vi.resetModules();
  const anew = await import(".");
  anew.setLanguage("zh-Hans");
  expect([anew.language.get(), anew.t("nav.threads")]).toEqual(["en", "Threads"]);
  await vi.waitFor(() => expect([anew.language.get(), anew.t("nav.threads")]).toEqual(["zh-Hans", "事情"]));
  anew.setLanguage("zh-Hant-HK");
  anew.setLanguage("en");
  await anew.learn("zh-Hant-HK");
  await new Promise((go) => setTimeout(go));
  expect(anew.language.get()).toBe("en");
});
