import type { LngLat } from "../api/proposed";

type Place = { name: string; kind: "saved" | "public"; circle: string | null; at: LngLat; radius_m: number | null };
export const PLACES: Record<string, Place>;
export const STATIONS: Record<string, { name: string; at: LngLat }>;
export const TRACK: [string, string, LngLat[]][];
export const WAYS: Record<string, LngLat[]>;
