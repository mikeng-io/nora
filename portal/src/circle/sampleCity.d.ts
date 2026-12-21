export const PL: Record<string, [string, number, number]>;
export const RD: Record<string, [string, string, [number, number][]]>;
export function toUnits(lngLat: [number, number]): [number, number];
export function toLngLat(units: [number, number]): [number, number];
export const UNIT_METRES: number;
