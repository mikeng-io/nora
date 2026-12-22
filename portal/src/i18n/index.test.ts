import { afterEach, expect, test } from "vitest";
import { age, clock } from "../time";
import { inLanguage, language, LANGUAGES, listed, parts, setLanguage, spoken, t, tn, type Language, type MessageKey } from ".";
import { en } from "./en";
import { hans } from "./zh-Hans";
import { hant } from "./zh-Hant";

afterEach(() => setLanguage("en"));
const blanks = (text: string) => [...new Set(text.match(/\{\w+\}/g))].sort();

test.each([["Traditional", hant], ["Simplified", hans]])("every %s message has the blanks its English one has, and words", (_, words) => {
  for (const [key, text] of Object.entries(words)) {
    expect([key, blanks(text)]).toEqual([key, blanks(en[key as MessageKey])]);
    expect(text.trim()).not.toBe("");
  }
});

test("neither Chinese catalogue has letters only the other one uses", () => {
  expect(Object.values(hant).join("").match(/[们这个时间问对发会说读让请后边国图无与为听写页开关闭]/g)).toBeNull();
  expect(Object.values(hans).join("").match(/[們這個時間問對發會說讀讓請後邊國圖無與為聽寫頁開關閉]/g)).toBeNull();
});

test("the device's own language decides until one is chosen", () => {
  expect([["zh-HK"], ["zh-TW"], ["yue"], ["zh-CN"], ["zh"], ["zh-Hans-HK"], ["fr", "zh-HK", "en"], ["fr"], ["not a tag", "en-GB"], []].map(spoken))
    .toEqual(["zh-Hant-HK", "zh-Hant-HK", "zh-Hant-HK", "zh-Hans", "zh-Hans", "zh-Hans", "zh-Hant-HK", "en", "en", "en"]);
});

test("words, counts, times and lists follow the language chosen, and the page says which it is", () => {
  const now = new Date(2026, 11, 22, 19, 5), then = new Date(2026, 11, 21, 9, 0).toISOString();
  const said = (l: Language) => {
    setLanguage(l);
    return [document.documentElement.lang, t("nav.threads"), tn("length.hours", 1), clock(then, now), age(then, now), listed(["A", "B"]), parts(["A", null, "B"])];
  };
  expect(said("en")).toEqual(["en", "Threads", "1 hour", "Mon 09:00", "yesterday", "A, B", "A, B"]);
  expect(said("zh-Hant-HK")).toEqual(["zh-Hant-HK", "事情", "1 小時", "週一 09:00", "昨日", "A、B", "A，B"]);
  expect(said("zh-Hans")).toEqual(["zh-Hans", "事情", "1 小时", "周一 09:00", "昨天", "A、B", "A，B"]);
  expect(localStorage.getItem("nora.language")).toBe("zh-Hans");
});

test("what writes for a language is made once for each", () => {
  let made = 0;
  const writer = inLanguage((l) => (made++, l));
  for (const l of [...Object.keys(LANGUAGES), ...Object.keys(LANGUAGES)] as Language[]) { language.set(l); expect(writer()).toBe(l); }
  expect(made).toBe(3);
});
