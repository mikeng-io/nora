// Phone numbers of every country: the one form that is sent, and how each is written at home. The table of them is loaded with the field that asks.
import { AsYouType, getCountries, getCountryCallingCode, isSupportedCountry, parsePhoneNumberFromString, type CountryCode } from "libphonenumber-js/min";
import table from "libphonenumber-js/min/metadata";
import { inLanguage } from "../i18n";
import { attempt } from "../shell/store";

export type { CountryCode };
/** What stands in the field, and the country it is read in. */
export type Written = { country: CountryCode; text: string };

const KEPT = "nora/country";
export const keepCountry = (country: CountryCode) => attempt(() => localStorage.setItem(KEPT, country), undefined);
/** The country chosen last on this device; until then the device's own, or Hong Kong. A device in Hong Kong is often set to the English of another country, so its clock is asked first. */
export function firstCountry(): CountryCode {
  const kept = attempt(() => localStorage.getItem(KEPT), null);
  const home = Intl.DateTimeFormat().resolvedOptions().timeZone === "Asia/Hong_Kong" ? "HK" : navigator.languages.map((tag) => attempt(() => new Intl.Locale(tag).region, undefined)).find(Boolean);
  return [kept, home].find((code): code is CountryCode => !!code && isSupportedCountry(code)) ?? "HK";
}

export const dialOf = (country: CountryCode): string => getCountryCallingCode(country);
/** The countries of one calling code, the one that most of its numbers are of first. */
const sharing = (dial: string) => (table.country_calling_codes as Record<string, CountryCode[]>)[dial] ?? [];

/** What a Chinese keyboard writes wide, as the plain digits it stands for, without what people and address books put between them. Two noughts are how many phones write the plus. */
export const digits = (typed: string) => typed.normalize("NFKC").replace(/[^\d+]/g, "").replace(/(?!^)\+/g, "").replace(/^00(?=[1-9])/, "+");

/** The country that a number with a plus names. While that is not told yet, or may be any of several, it stays the one chosen. */
function named(number: string, now: CountryCode): CountryCode {
  const writer = new AsYouType();
  writer.input(number);
  const dial = writer.getCallingCode(), told = writer.getCountry() ?? (dial && dial !== dialOf(now) ? sharing(dial)[0] : now);
  return told && isSupportedCountry(told) ? told : now;
}

/** What was typed, in the groups that its country writes. */
export function written(typed: string, country: CountryCode): Written {
  const number = digits(typed);
  return number.startsWith("+") ? { country: named(number, country), text: new AsYouType().input(number) } : { country, text: new AsYouType(country).input(number) };
}

const valid = ({ country, text }: Written) => {
  const number = parsePhoneNumberFromString(digits(text), country);
  return number?.isValid() && number.countryCallingCode === dialOf(country) ? number : null;
};
/** The one form a number is sent in, or null where it cannot be one of that country. */
export const sentAs = (it: Written): string | null => valid(it)?.number ?? null;
/** A whole number with its country's code, as it is written at home, for the code stands beside it. */
export const settled = (it: Written): Written => ({ country: it.country, text: (it.text.startsWith("+") && valid(it)?.formatNational()) || it.text });

/** The same number in another country: without the code that names the one before. */
export const moved = ({ country: was, text }: Written, country: CountryCode): Written => written(digits(text).replace(new RegExp(`^\\+(${dialOf(was)})?`), ""), country);

/** The country's letters as a flag. Windows draws no flags and shows the two letters. */
export const flag = (country: string) => String.fromCodePoint(...[...country].map((c) => c.charCodeAt(0) - 65 + 0x1f1e6));

export type Country = { code: CountryCode; name: string; dial: string; known: string[] };
const plain = (text: string) => text.normalize("NFKD").replace(/\p{M}/gu, "").trim().toLowerCase();
/** Every country by its name in the reader's language, found by its English one and its letters too. */
export const countries = inLanguage((l): Country[] => {
  const by = (tag: string, style: "short" | "long") => { const names = new Intl.DisplayNames(tag, { type: "region", style }); return (code: string) => names.of(code)!; };
  const short = by(l, "short"), all = [short, by(l, "long"), by("en", "short"), by("en", "long")];
  // The short name is the everyday one, unless it is letters alone: Hong Kong, but United States.
  return getCountries().map((code) => ({ code, name: /^[A-Z]+$/.test(short(code)) ? all[1]!(code) : short(code), dial: dialOf(code), known: [code, ...all.map((name) => name(code))].map(plain) }))
    .sort(((order) => (a, b) => order.compare(a.name, b.name))(new Intl.Collator(l)));
});
export const nameOf = (country: CountryCode) => countries().find((c) => c.code === country)!.name;

/** The countries that match, by name, letters or calling code, the closest first. */
export function search(typed: string): Country[] {
  const words = plain(typed), dial = /^[+\d\s]+$/.test(words) ? digits(words).replace("+", "") : "";
  const rank = ({ code, dial: its, known }: Country) => {
    if (dial) return its === dial ? sharing(dial).indexOf(code) / 100 : its.startsWith(dial) ? its.length : null;
    return known.includes(words) ? 0 : known.some((n) => n.startsWith(words)) ? 1 : known.some((n) => n.split(/[\s(-]+/).some((w) => w.startsWith(words))) ? 2 : known.some((n) => n.includes(words)) ? 3 : null;
  };
  return countries().map((c) => ({ c, at: rank(c) })).filter((r): r is { c: Country; at: number } => r.at !== null).sort((a, b) => a.at - b.at).map((r) => r.c);
}
