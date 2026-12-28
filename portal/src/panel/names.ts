/** The pages of the control panel, by their names in its address and in the order of its menu. The first has none. By itself, for the router knows them before the panel is loaded. */
export const PAGES = ["overview", "people", "rooms", "connections", "behaviour", "activity", "usage", "health", "instance", "set-up"] as const;
/** What of a page is shown, by its names in the address. */
export const VIEWS = ["kind", "group", "outcome", "day", "by", "find", "who", "sort", "platform", "month", "split", "show", "days"] as const;
export type PageName = (typeof PAGES)[number];
