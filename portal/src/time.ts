const DAY = 86_400_000;

function startOfDay(d: Date): number {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
}

const hm = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const weekday = new Intl.DateTimeFormat(undefined, { weekday: "short" });
const dayMonth = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short" });
const relative = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });

/** When something happens or happened, as short as the distance from now allows. */
export function clock(iso: string, now = new Date()): string {
  const t = new Date(iso);
  const days = Math.round((startOfDay(t) - startOfDay(now)) / DAY);
  if (days === 0) return hm.format(t);
  if (days === 1 || days === -1) return `${capital(relative.format(days, "day"))} ${hm.format(t)}`;
  if (Math.abs(days) < 7) return `${weekday.format(t)} ${hm.format(t)}`;
  return dayMonth.format(t);
}

/** How old something is: "5 minutes ago", "3 days ago". */
export function age(iso: string, now = new Date()): string {
  const seconds = (new Date(iso).getTime() - now.getTime()) / 1000;
  const units: [Intl.RelativeTimeFormatUnit, number][] = [
    ["day", 86_400], ["hour", 3_600], ["minute", 60],
  ];
  for (const [unit, size] of units) {
    if (Math.abs(seconds) >= size) return relative.format(Math.round(seconds / size), unit);
  }
  return relative.format(0, "minute");
}

function capital(s: string): string {
  return s.charAt(0).toUpperCase() + s.slice(1);
}
