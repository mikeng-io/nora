// The phone field: its country, how the number is written there, and the one form that leaves it. The numbers are those kept for examples.
import { act, useRef, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";
import { learn, setLanguage } from "../i18n";
import PhoneField, { type Phone } from "./PhoneField";
import { countries, firstCountry, search } from "./phone";

let box: HTMLElement, root: Root, phone: Phone | null, submitted: number;
function Form() {
  const [value, setValue] = useState<Phone | null>(null), field = useRef<HTMLInputElement>(null);
  phone = value;
  return <form onSubmit={(e) => (e.preventDefault(), submitted++)}><PhoneField id="acct" value={value} onChange={setValue} field={field} /></form>;
}
beforeAll(async () => { await learn("zh-Hant-HK"); await learn("zh-Hans"); });
beforeEach(async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  Object.assign(HTMLDialogElement.prototype, { showModal(this: HTMLDialogElement) { this.open = true; }, close(this: HTMLDialogElement) { this.open = false; } });
  localStorage.setItem("nora/country", "HK");
  submitted = 0;
  document.body.append((box = document.createElement("div")));
  await act(async () => (root = createRoot(box)).render(<Form />));
});
afterEach(async () => {
  await act(async () => root.unmount());
  document.body.replaceChildren();
  localStorage.clear();
  setLanguage("en");
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const field = () => box.querySelector<HTMLInputElement>("#acct")!, dial = () => box.querySelector<HTMLButtonElement>(".dial")!, finder = () => box.querySelector<HTMLInputElement>("[role=combobox]")!;
/** What a browser does as a key is pressed: the text and the caret change first, and then it tells. */
const put = (el: HTMLInputElement, value: string, caret = value.length, inputType = "insertText") => act(async () => {
  el.focus();
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(el, value);
  el.setSelectionRange(caret, caret);
  el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType }));
});
const type = async (keys: string) => { for (const key of keys) { const { value, selectionStart: at } = field(); await put(field(), value.slice(0, at!) + key + value.slice(at!), at! + 1); } };
const press = (key: string) => act(async () => void finder().dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true })));
const stands = () => [dial().textContent!.replace(/[^+\d]/g, ""), field().value, phone?.sent];
const options = () => [...box.querySelectorAll("[role=option] .cn")].map((o) => o.textContent);

test("a number is grouped as its country writes it while it is typed, and leaves in one form", async () => {
  await type("2123");
  expect(stands()).toEqual(["+852", "2123", null]);
  await type("4");
  expect(stands()).toEqual(["+852", "2123 4", null]);
  await act(async () => dial().click());
  await put(finder(), "france");
  await press("Enter");
  await put(field(), "");
  await type("0１99000000");
  expect(stands()).toEqual(["+33", "01 99 00 00 00", "+33199000000"]);
});

test.each(["+33 1 99 00 00 00", "0033199000000", "（＋３３）1 99 00 00 00", "\u202a+33 1 99 00 00 00\u202c"])("one that is pasted or filled in as %s brings its country with it", async (number) => {
  await put(field(), number, number.length, "insertFromPaste");
  expect(stands()).toEqual(["+33", "01 99 00 00 00", "+33199000000"]);
  expect({ ...localStorage }).toEqual({ "nora.language": "en", "nora/country": "FR" });
});

test("one typed with its country's code is left alone until the field is", async () => {
  await type("+12025550123");
  expect(stands()).toEqual(["+1", "+1 202 555 0123", "+12025550123"]);
  await act(async () => field().blur());
  expect(stands()).toEqual(["+1", "(202) 555-0123", "+12025550123"]);
});

test("a number that its country cannot have has no form to be sent in", async () => {
  for (const [number, sent] of [["0000 0000", null], ["00", null], ["2123", null], ["2025550123", null], ["+1 202 555 0123", "+12025550123"]] as const) {
    await put(field(), number, number.length, "insertFromPaste");
    expect([number, phone!.sent]).toEqual([number, sent]);
  }
});

test("what is changed in the middle keeps the caret there, and taking away a gap takes the digit before it", async () => {
  await put(field(), "21234", 5, "insertFromPaste");
  field().setSelectionRange(2, 2);
  await type("9");
  expect([field().value, field().selectionStart]).toEqual(["2192 34", 3]);
  await put(field(), "219234", 4, "deleteContentBackward");
  expect([field().value, field().selectionStart]).toEqual(["2193 4", 3]);
});

test("the list is searched and gone through by keyboard, and the country is remembered without the number", async () => {
  await put(field(), "0199000000", 10, "insertFromPaste");
  await act(async () => dial().click());
  expect([options()[0], options().length]).toEqual(["Hong Kong", countries().length]);
  await put(finder(), "austr");
  expect(options()).toEqual(["Australia", "Austria"]);
  const active = () => document.getElementById(finder().getAttribute("aria-activedescendant")!)!.textContent;
  expect(active()).toContain("Australia");
  await press("ArrowDown");
  expect(active()).toContain("Austria");
  await press("ArrowUp");
  expect(active()).toContain("Australia");
  await put(finder(), "france");
  await press("Enter");
  expect([box.querySelector("dialog"), document.activeElement, submitted]).toEqual([null, field(), 0]);
  expect([dial().getAttribute("aria-label"), ...stands().slice(1)]).toEqual(["Country or region: France, +33", "01 99 00 00 00", "+33199000000"]);
  expect({ ...localStorage }).toEqual({ "nora.language": "en", "nora/country": "FR" });
});

test("Escape in the list is not heard by a window that the field stands in", async () => {
  await act(async () => dial().click());
  const heard: string[] = [], hear = (e: KeyboardEvent) => void heard.push(e.key);
  document.addEventListener("keydown", hear);
  await press("a");
  await press("Escape");
  document.removeEventListener("keydown", hear);
  expect(heard).toEqual(["a"]);
});

test("a country is found by its name in the reader's language or in English, its letters and its calling code", async () => {
  const first = (text: string) => search(text)[0]?.name;
  expect(["hong", "HK", "852", "+852", "united states", "uk", "1", "44", "reunion"].map(first)).toEqual(["Hong Kong", "Hong Kong", "Hong Kong", "Hong Kong", "United States", "United Kingdom", "United States", "United Kingdom", "Réunion"]);
  expect(search("nowhere at all")).toEqual([]);
  setLanguage("zh-Hant-HK");
  expect(["香港", "hong kong", "英國"].map(first)).toEqual(["香港", "香港", "英國"]);
  setLanguage("zh-Hans");
  expect(["香港", "英国"].map(first)).toEqual(["香港", "英国"]);
});

test("it begins with the country chosen last, then the device's own, and else with Hong Kong", () => {
  const device = (timeZone: string, languages: string[]) => {
    vi.spyOn(Intl.DateTimeFormat.prototype, "resolvedOptions").mockReturnValue({ timeZone } as never);
    vi.spyOn(navigator, "languages", "get").mockReturnValue(languages);
    return firstCountry();
  };
  expect(device("Europe/London", ["en-GB"])).toBe("HK");
  localStorage.clear();
  expect([device("Europe/London", ["en", "en-GB"]), device("Asia/Hong_Kong", ["en-US"]), device("Europe/London", ["en"])]).toEqual(["GB", "HK", "HK"]);
  localStorage.setItem("nora/country", "nowhere");
  expect(device("Europe/London", ["en-GB"])).toBe("GB");
});
