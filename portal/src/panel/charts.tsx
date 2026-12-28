// Everything of the panel that is drawn with the chart library, which comes with these alone and after the page's own words.
// A chart is for the eye. The same numbers stand in a table beside it (./dash.tsx), so nothing here is read out or takes the focus.
import { useId, type CSSProperties } from "react";
import { Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, XAxis, YAxis } from "recharts";
import { ChartContainer, ChartTooltip, ChartTooltipContent, type ChartConfig } from "@portal/ui/chart";

/** One thing that is counted: what it is called, its colour, and how it is told from the others without that: a fault is hatched, and what was left out is hollow. */
export type Series = { id: string; name: string; colour: string; look?: "hatched" | "hollow" };
/** `sofar`: it is not over, so it is drawn paler. */
export type Row = { label: string; long?: string; sofar?: boolean } & Record<string, string | number | boolean | null>;
type Say = (n: number) => string;

const configOf = (series: Series[]): ChartConfig => Object.fromEntries(series.map((s) => [s.id, { label: s.name, color: s.colour }]));
/** What stands beside the pointer. A part that is none is left out. */
const near = (series: Series[], say: Say) => (
  <ChartTooltip isAnimationActive={false} cursor={{ fill: "var(--p4)", stroke: "var(--p8)" }} content={<ChartTooltipContent labelFormatter={(_, all) => { const row = all[0]?.payload as Row | undefined; return row?.long ?? row?.label; }}
    formatter={(value, id) => { const s = series.find((x) => x.id === id); return !s || !value ? null : <span className="cp-near"><i data-look={s.look} style={{ "--c": s.colour } as CSSProperties} />{s.name}<b>{say(Number(value))}</b></span>; }} />} />
);
function Hatch({ id, colour }: { id: string; colour: string }) {
  return <pattern id={id} width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="6" height="6" fill={colour} opacity=".35" /><rect width="3" height="6" fill={colour} /></pattern>;
}

/** Even, round numbers from none to at least `most`: 0, 20, 40, 60 and never 0, 55, 110. Of money that was none there is that alone, for no other sum is near it. */
export function steps(most: number, broken: boolean): number[] {
  if (broken && !most) return [0];
  const rough = Math.max(most, broken ? 1e-6 : 3) / 3, ten = 10 ** Math.floor(Math.log10(rough)), step = [1, 2, 2.5, 5, 10].map((n) => n * ten).find((n) => n >= rough && (broken || Number.isInteger(n)))!;
  return Array.from({ length: Math.max(1, Math.ceil(most / step - 1e-9)) + 1 }, (_, i) => Number((i * step).toPrecision(12)));
}

/** Bars on one shared zero, each of its parts on the other. `across`: they lie, each beside its name. */
export function Bars({ rows, series, say, axis = say, across = false, broken = false, every }: { rows: Row[]; series: Series[]; say: Say; /** What stands at the lines, where that takes more digits: they are `step` apart. */ axis?: (n: number, step: number) => string; across?: boolean; /** What is counted is no whole number, as money is. */ broken?: boolean; /** Which names stand under it, where not as many as fit. */ every?: string[] }) {
  const id = useId().replace(/\W/g, "");
  // As wide as its longest number, for the library measures them before the letters are there.
  const most = Math.max(0, ...rows.map((r) => series.reduce((n, s) => n + Number(r[s.id] ?? 0), 0))), ticks = steps(most, broken), at = (n: number) => (most ? axis(n, ticks[1]!) : say(n)), wide = 14 + 8 * Math.max(...ticks.map((n) => at(n).length));
  const names = { dataKey: "label", type: "category", tickLine: false, axisLine: false } as const, numbers = { type: "number", tickLine: false, axisLine: false, ticks, domain: [0, ticks.at(-1) || 1], tickFormatter: at, /* Where all of it is none the library forgets the range it was given, and draws no axis. */ ...(!most && { allowDataOverflow: true }) } as const;
  return (
    <ChartContainer config={configOf(series)}>
      <BarChart data={rows} layout={across ? "vertical" : "horizontal"} margin={{ top: 10, right: 14, bottom: 0, left: 0 }} accessibilityLayer={false}>
        <defs>{series.filter((s) => s.look === "hatched").map((s) => <Hatch key={s.id} id={`${id}${s.id}`} colour={s.colour} />)}</defs>
        <CartesianGrid vertical={across} horizontal={!across} syncWithTicks stroke="var(--p6)" />
        {across ? <><XAxis {...numbers} /><YAxis {...names} width={104} /></> : <><XAxis {...names} {...(every && { ticks: every, interval: 0 })} /><YAxis {...numbers} width={wide} /></>}
        {near(series, say)}
        {series.map((s) => (
          <Bar key={s.id} dataKey={s.id} stackId="all" isAnimationActive={false} fill={s.look === "hatched" ? `url(#${id}${s.id})` : s.look === "hollow" ? "var(--raised)" : s.colour} stroke={s.look === "hollow" ? s.colour : "var(--raised)"} strokeWidth={1} radius={2} maxBarSize={24}>
            {rows.some((r) => r.sofar) && rows.map((r, i) => <Cell key={i} opacity={r.sofar ? 0.5 : 1} />)}
          </Bar>
        ))}
      </BarChart>
    </ChartContainer>
  );
}

/** How a figure went, in one small line without any number: those are beside it. */
export function Spark({ values }: { values: (number | null)[] }) {
  return (
    <ChartContainer config={{ value: { color: "var(--indigo)" } }}>
      <AreaChart data={values.map((value) => ({ value }))} margin={{ top: 4, right: 0, bottom: 1, left: 0 }} accessibilityLayer={false}>
        <YAxis hide domain={[0, "dataMax"]} />
        <Area dataKey="value" type="monotone" stroke="var(--indigo)" strokeWidth={2} fill="var(--indigo)" fillOpacity={0.1} dot={false} activeDot={false} isAnimationActive={false} />
      </AreaChart>
    </ChartContainer>
  );
}
