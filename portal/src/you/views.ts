/** The two sides of the page, by their names in its address. */
export const VIEWS = ["beliefs", "control"] as const;
export type View = (typeof VIEWS)[number];
