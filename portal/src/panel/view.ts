import { useNavigate, useSearch } from "@tanstack/react-router";

/** What of a page is shown, kept in its address: so it can be sent, and the way back leads to it. What is left out there is as it is by itself. Nobody's name goes in, for addresses are logged. */
export function useView<K extends string>(): [Partial<Record<K, string>>, (part: Partial<Record<K, string | undefined>>) => void] {
  const view = useSearch({ strict: false } as never) as Partial<Record<K, string>>, go = useNavigate();
  return [view, (part) => void go({ to: ".", search: ((was: object) => ({ ...was, ...part })) as never, replace: true, viewTransition: false })];
}
