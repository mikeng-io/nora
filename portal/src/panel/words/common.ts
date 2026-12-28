import { saying } from "./in-each";
import { shared } from "./shared";

/** The words that more than one part says, without those of the parts. What is drawn outside of the panel too, such as its table, says these alone, so that no other page loads all the rest. */
export const { p, pn } = saying(shared);
