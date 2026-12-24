/** The parts of the page, by their names in its address. */
export const VIEWS = ["people", "rooms", "nora"] as const;
export type View = (typeof VIEWS)[number];
