import { useNavigate, useSearch } from "@tanstack/react-router";
import type { VIEWS } from "./names";

type View = (typeof VIEWS)[number];

/** What of a page is shown, kept in its address: so it can be sent, and the way back leads to it. What is left out there is as it is by itself. Nobody's name goes in, for addresses are logged. */
export function useView(): [Partial<Record<View, string>>, (part: Partial<Record<View, string | undefined>>) => void] {
  const view = useSearch({ strict: false } as never) as Partial<Record<View, string>>, go = useNavigate();
  return [view, (part) => void go({ to: ".", search: ((was: object) => ({ ...was, ...part })) as never, replace: true, viewTransition: false, /* What opened something over the page is still known for the step that did. */ state: true })];
}
