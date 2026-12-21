import type { Basemap } from "./basemap";

export type MapPerson = { id: string; line: string; age: string; at: [number, number] | null };

export type MapHandle = {
  destroy(): void;
  pick(person: string | null): void;
  fitAll(): void;
  setLost(on: boolean): void;
  setDown(on: boolean): void;
  people(): MapPerson[];
};

export type MapDeps = {
  ic(name: string): string;
  P: Record<string, [string, number]>;
  T: Record<string, { t: string }>;
  av(key: string): string;
  avs(keys: string[]): string;
  swap(el: Element, html: string): void;
  reduce: boolean;
  onOpen(thread: string): void;
  onAsk(about: string): void;
  mini: boolean;
  basemap: Basemap;
};

export function mountMap(root: HTMLElement, deps: MapDeps): MapHandle;
