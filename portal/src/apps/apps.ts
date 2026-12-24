import { useQuery } from "@tanstack/react-query";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";

const NONE: Schemas["NamedApp"][] = [];
/** The apps that this installation names. Each has a place in the menu and is shown on the one page they share, so another app, or a newer one, changes nothing here. */
export const useApps = () => useQuery(q.installation).data?.payload?.items[0]?.apps ?? NONE;
