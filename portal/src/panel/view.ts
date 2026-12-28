import { useLocation, useNavigate, useSearch } from "@tanstack/react-router";
import type { VIEWS } from "./names";

type Shown = Partial<Record<Exclude<(typeof VIEWS)[number], "page">, string> & { page: string | number }>;

/** What of a page is shown, kept in its address: so it can be sent, and the way back leads to it. What is left out there is as it is by itself. Nobody's name goes in, for addresses are logged. Whatever else changes, a table begins at its first page again. */
export function useView(): [Shown, (part: { [K in keyof Shown]: Shown[K] | undefined }, /** Whether the way back leads to how it was before. */ step?: boolean) => void] {
  const view = useSearch({ strict: false } as never) as Shown, go = useNavigate();
  return [view, (part, step = false) => void go({ to: ".", search: ((was: object) => ({ ...was, page: undefined, ...part })) as never, replace: !step, viewTransition: false, /* What opened something over the page is still known for the step that did. */ ...(!step && { state: true }) })];
}

type From = { path: string; view: Shown };
/** What a link to one thing takes along. How its list was chosen is not in the address of the thing, which is the same from everywhere, but beside it in the browser's step, for the way back. */
export function useOnward() {
  const [{ over: _, ...view }] = useView(), from: From = { path: useLocation({ select: ({ pathname }) => pathname }), view };
  return { search: {} as never, state: { from } as never };
}
/** How the list of that address was when it led here, or as it is by itself. */
export function useCameFrom(path: string): Shown {
  const from = useLocation({ select: ({ state }) => (state as { from?: From } | undefined)?.from });
  return from?.path === path ? from.view : {};
}
