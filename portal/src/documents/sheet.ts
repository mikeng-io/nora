/** A document's sheet has one name in the list and on its own page, so opening it grows the one into the other. */
export const sheetName = (id: string) => `sheet-${CSS.escape(id)}`;
