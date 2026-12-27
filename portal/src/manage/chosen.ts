import type { Place } from "../api/managed";
import { store } from "../shell/store";

/** What they look after, of several, that the pages of people and of rooms show. It lasts as long as the one who chose it is here (../shell/session.ts). */
export const chosen = store<Place | null>(null);
