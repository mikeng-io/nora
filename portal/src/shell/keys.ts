/** A key that belongs to the characters being composed, as Chinese is, and not to the page. Safari says so only by its number. */
export const composing = (e: { isComposing: boolean; keyCode: number }) => e.isComposing || e.keyCode === 229;
