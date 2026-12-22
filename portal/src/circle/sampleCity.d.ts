import type { LngLat, MapPlace } from "../api/proposed";

type Place = Omit<MapPlace, "id" | "by"> & { by: string[] };
export const PLACES: Record<string, Place>;
export const STATIONS: Record<string, { name: string; at: LngLat }>;
export const TRACK: [string, string, LngLat[]][];
export const WAYS: Record<string, LngLat[]>;
export const WALK: Record<"gate" | "shelter" | "eastPath", LngLat>;
