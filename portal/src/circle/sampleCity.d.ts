import type { LngLat } from "../api/proposed";
import type { people, rooms } from "../api/sample/common";

type Somebody = keyof typeof people;
type Place = { name: string; kind?: "home"; people?: Somebody[]; room?: keyof typeof rooms; saved_by?: Somebody; note?: string; at: LngLat; radius_m: number | null };
export const PLACES: Record<string, Place>;
export const STATIONS: Record<string, { name: string; at: LngLat }>;
export const WAYS: Record<string, LngLat[]>;
export const WALK: Record<"gate" | "shelter" | "eastPath", LngLat>;
