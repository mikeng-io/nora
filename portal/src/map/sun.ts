export type Sun = { azimuth: number; altitude: number };

const RAD = Math.PI / 180;

/** Where the sun stands over a point, in radians: azimuth clockwise from north, and altitude. */
export function sunAt(ms: number, [lng, lat]: [number, number]): Sun {
  const d = ms / 86_400_000 + 2_440_587.5 - 2_451_545;
  const m = RAD * (357.5291 + 0.98560028 * d);
  const centre = RAD * (1.9148 * Math.sin(m) + 0.02 * Math.sin(2 * m) + 0.0003 * Math.sin(3 * m));
  const l = m + centre + RAD * 102.9372 + Math.PI;
  const tilt = RAD * 23.4397;
  const dec = Math.asin(Math.sin(tilt) * Math.sin(l));
  const ra = Math.atan2(Math.sin(l) * Math.cos(tilt), Math.cos(l));
  const hour = RAD * (280.16 + 360.9856235 * d) + RAD * lng - ra;
  const phi = RAD * lat;
  return {
    azimuth: Math.PI + Math.atan2(Math.sin(hour), Math.cos(hour) * Math.sin(phi) - Math.tan(dec) * Math.cos(phi)),
    altitude: Math.asin(Math.sin(phi) * Math.sin(dec) + Math.cos(phi) * Math.cos(dec) * Math.cos(hour)),
  };
}

/** How much daylight there is, from 0 at dusk to 1 once the sun is well up. */
export const daylight = (sun: Sun) => Math.min(1, Math.max(0, (sun.altitude / RAD + 2) / 14));
