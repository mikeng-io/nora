import { useQuery } from "@tanstack/react-query";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";

const NONE: Schemas["NamedApp"][] = [];
/** The apps of a site of their own that this installation names. There is a page Game only where there is one. */
export const useApps = () => useQuery(q.installation).data?.payload?.items[0]?.apps ?? NONE;
