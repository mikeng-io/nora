/** The pages of the control panel, by their names in its address and in the order of its menu. The first has none. By itself, for the router knows them before the panel is loaded. */
export const PAGES = ["overview", "people", "rooms", "connections", "behaviour", "activity", "usage", "health", "instance", "set-up"] as const;
/** What of a page is shown, by its names in the address. `over` is what is open over it on a phone, and has that name to itself: the page behind it stays as it was chosen. */
export const VIEWS = ["over", "kind", "group", "outcome", "day", "by", "find", "who", "sort", "platform", "month", "split", "show", "days", "page"] as const;
export type PageName = (typeof PAGES)[number];

const plain = (model: string) => model.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
/** What a model's price is called in its address. Its own name may hold a stroke, a dot or capitals, and an address none of them. Where two of `among` come to the same, the later has a number. */
export function priceName(model: string, among: string[] = []): string {
  const name = plain(model) || "model", same = among.filter((x) => plain(x) === plain(model)).sort((a, b) => Number(b === name) - Number(a === name) || (a < b ? -1 : 1)), at = same.indexOf(model);
  return at > 0 ? `${name}--${at + 1}` : name;
}
