import { useQuery } from "@tanstack/react-query";
import type { Schemas } from "../api/client";
import { q } from "../api/queries";
import { secure } from "../shell/secure";

const NONE: Schemas["NamedApp"][] = [];
/** The apps of a site of their own that this installation names. The menu leads to each, under the name it gives, skipping any address a browser should not open. */
export const useApps = () => useQuery(q.installation).data?.payload?.items[0]?.apps?.filter((x) => secure(x.url)) ?? NONE;
