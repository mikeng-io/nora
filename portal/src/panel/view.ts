import { useNavigate, useSearch } from "@tanstack/react-router";
import type { VIEWS } from "./names";

type Shown = Partial<Record<Exclude<(typeof VIEWS)[number], "page">, string> & { page: string | number }>;

/** What of a page is shown, kept in its address: so it can be sent, and the way back leads to it. What is left out there is as it is by itself. Nobody's name goes in, for addresses are logged. Whatever else changes, a table begins at its first page again. */
export function useView(): [Shown, (part: { [K in keyof Shown]: Shown[K] | undefined }) => void] {
  const view = useSearch({ strict: false } as never) as Shown, go = useNavigate();
  return [view, (part) => void go({ to: ".", search: ((was: object) => ({ ...was, page: undefined, ...part })) as never, replace: true, viewTransition: false, /* What opened something over the page is still known for the step that did. */ state: true })];
}
