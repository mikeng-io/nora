/** The pages of the control panel, by their names in its address and in the order of its menu. The first has none. By itself, for the router knows them before the panel is loaded. */
export const PAGES = ["overview", "people", "rooms", "connections", "behaviour", "audit-log", "usage", "health", "instance", "set-up"] as const;
/** What of a page is shown, by its names in the address. `over` is what is open over it on a phone, and has that name to itself: the page behind it stays as it was chosen. */
export const VIEWS = ["over", "kind", "group", "outcome", "day", "by", "find", "who", "sort", "platform", "month", "split", "show", "days", "page"] as const;
export type PageName = (typeof PAGES)[number];
/** What of a panel page is shown in the address query string. */
export type PanelView = Partial<Record<Exclude<(typeof VIEWS)[number], "page">, string> & { page: string | number }>;

/** A short sum of a whole name (FNV-1a), to tell apart names that read alike. */
const sum = (text: string) => new TextEncoder().encode(text).reduce((all, byte) => Math.imul(all ^ byte, 16777619) >>> 0, 2166136261).toString(16).padStart(8, "0");
/** What reads of a name, with a sum of the whole behind a `~`, which no plain name holds: for one that can't stand as it is. */
export const toldApart = (read: string, whole = read) => `${read.toLowerCase().replace(/[^a-z0-9._-]+/g, "-").replace(/^-+|-+$/g, "")}~${sum(whole)}`;
/** What a model's price is called in its address, by its own name and nothing else, and a provider of models too. A name that is plain there stands as it is. Any other, with a stroke or a capital in it, is told apart by its sum: so no two names come to one address. */
export function priceName(model: string): string {
  // Of dots alone it would be a step in the address and no name.
  return /^[a-z0-9._-]+$/.test(model) && !/^\.+$/.test(model) ? model : toldApart(model);
}
