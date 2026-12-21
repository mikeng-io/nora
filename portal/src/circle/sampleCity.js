// The sample's places on a real map of Hong Kong: public streets and MTR stations, with
// invented names where the sample needs them. Nobody real lives or goes anywhere here.
//
// The map engine works in units of 6 m east and south of a fixed origin, so its timing and
// distances read as they did in the draft; the basemap is drawn in longitude and latitude.

const ORIGIN = [114.14, 22.29];
const UNIT_M = 6;
const KX = (111320 * Math.cos((ORIGIN[1] * Math.PI) / 180)) / UNIT_M;
// One metre north spans what one metre east does, as on the Web Mercator basemap.
const KY = 111320 / UNIT_M;

/** Longitude and latitude to engine units. */
export const toUnits = ([lng, lat]) => [(lng - ORIGIN[0]) * KX, (ORIGIN[1] - lat) * KY];
/** Engine units to longitude and latitude. */
export const toLngLat = ([x, y]) => [ORIGIN[0] + x / KX, ORIGIN[1] - y / KY];
/** Metres an engine unit spans, to turn a zoom level into pixels per unit. */
export const UNIT_METRES = UNIT_M;

const place = (name, lngLat) => [name, ...toUnits(lngLat)];

export const PL = {
  flat: place('Flat 12', [114.1428, 22.2860]),
  kiln: place('Kiln Street', [114.1522, 22.2836]),
  pier: place('Harbour Lane', [114.1517, 22.2867]),
  hill: place('The Peak', [114.1497, 22.2712]),
  studio: place("Mei's studio", [114.1752, 22.2768]),
  station: place('Admiralty', [114.1648, 22.2794]),
  cross: place('Central', [114.1580, 22.2820]),
  north: place('Causeway Bay', [114.1849, 22.2800]),
};

/* a road or rail stretch is [from, to, the way it goes]; the rail line is u, v and w */
const way = (from, to, points) => [from, to, points.map(toUnits)];
export const RD = {
  a: way('flat', 'kiln', [[114.1428, 22.2860], [114.1468, 22.2857], [114.1497, 22.2849], [114.1522, 22.2836]]),
  b: way('kiln', 'pier', [[114.1522, 22.2836], [114.1514, 22.2850], [114.1517, 22.2867]]),
  c: way('flat', 'hill', [[114.1428, 22.2860], [114.1437, 22.2812], [114.1452, 22.2771], [114.1478, 22.2733], [114.1497, 22.2712]]),
  d: way('station', 'kiln', [[114.1648, 22.2794], [114.1601, 22.2809], [114.1558, 22.2824], [114.1522, 22.2836]]),
  e: way('station', 'studio', [[114.1648, 22.2794], [114.1699, 22.2781], [114.1752, 22.2768]]),
  f: way('studio', 'pier', [[114.1752, 22.2768], [114.1724, 22.2808], [114.1661, 22.2843], [114.1590, 22.2866], [114.1517, 22.2867]]),
  g: way('hill', 'station', [[114.1497, 22.2712], [114.1541, 22.2731], [114.1597, 22.2762], [114.1648, 22.2794]]),
  u: way('pier', 'cross', [[114.1517, 22.2867], [114.1549, 22.2845], [114.1580, 22.2820]]),
  v: way('cross', 'station', [[114.1580, 22.2820], [114.1648, 22.2794]]),
  w: way('station', 'north', [[114.1648, 22.2794], [114.1730, 22.2775], [114.1790, 22.2788], [114.1849, 22.2800]]),
};

