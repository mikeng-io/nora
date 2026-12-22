import { useSyncExternalStore } from "react";

/** A small value the whole page shares, such as the theme or whether the conversation is open. */
export function store<T>(initial: T) {
  let value = initial;
  const listeners = new Set<() => void>();
  const subscribe = (l: () => void) => (listeners.add(l), () => void listeners.delete(l));
  return {
    get: () => value,
    subscribe,
    set(next: T) {
      if (next === value) return;
      value = next;
      listeners.forEach((l) => l());
    },
    use(): T {
      return useSyncExternalStore(subscribe, () => value);
    },
  };
}

export type Store<T> = ReturnType<typeof store<T>>;

/** A device may refuse storage; what needs it then goes without. */
export function attempt<T>(work: () => T, otherwise: T): T {
  try {
    return work();
  } catch {
    return otherwise;
  }
}
