// The sample's own time: a Sunday at 14:06, so its people, plans and words agree whenever it
// is opened. It runs fast at first, because a car crossing town is dull at its true pace.
const FAST = 20;
const FAST_FOR = (54 * 60_000) / FAST;

const opened = Date.now();
const start = (() => {
  const d = new Date(opened);
  d.setDate(d.getDate() - d.getDay());
  return d.setHours(14, 6, 0, 0);
})();

/** How many of its seconds pass in one of ours. */
export const samplePace = () => (Date.now() - opened < FAST_FOR ? FAST : 1);

export function sampleNow(): number {
  const since = Date.now() - opened;
  return start + Math.min(since, FAST_FOR) * FAST + Math.max(0, since - FAST_FOR);
}
