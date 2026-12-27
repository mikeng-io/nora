// Everything of the panel that is drawn with the chart library, which comes with these alone and after the page's own words.
// A chart is for the eye. The same numbers stand in a table beside it (./dash.tsx), so nothing here is read out or takes the focus.
import { useId, type ReactNode } from "react";
import { Area, AreaChart, Bar, BarChart, CartesianGrid, Pie, PieChart, XAxis, YAxis } from "recharts";
import { ChartContainer, ChartTooltip, ChartTooltipContent, type ChartConfig } from "@portal/ui/chart";

/** One thing that is counted: what it is called, its colour, and whether it is a fault, which is hatched as well. */
export type Series = { id: string; name: string; colour: string; hatched?: boolean };
export type Row = { label: string; long?: string } & Record<string, string | number | null>;
type Say = (n: number) => string;

const configOf = (series: Series[]): ChartConfig => Object.fromEntries(series.map((s) => [s.id, { label: s.name, color: s.colour }]));
/** What stands beside the pointer. A part that is none is left out. */
const near = (series: Series[], say: Say) => (
  <ChartTooltip isAnimationActive={false} cursor={{ fill: "var(--p4)", stroke: "var(--p8)" }} content={<ChartTooltipContent labelFormatter={(_, all) => { const row = all[0]?.payload as Row | undefined; return row?.long ?? row?.label; }}
    formatter={(value, id) => { const s = series.find((x) => x.id === id); return !s || !value ? null : <span className="cp-near"><i data-hatched={s.hatched || undefined} style={{ background: s.colour }} />{s.name}<b>{say(Number(value))}</b></span>; }} />} />
);
function Hatch({ id, colour }: { id: string; colour: string }) {
  return <pattern id={id} width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="6" height="6" fill={colour} opacity=".35" /><rect width="3" height="6" fill={colour} /></pattern>;
}

/** Bars on one shared zero, each of its parts on the other. `across`: they lie, each beside its name. */
export function Bars({ rows, series, say, across = false, broken = false, every }: { rows: Row[]; series: Series[]; say: Say; across?: boolean; /** What is counted is no whole number, as money is. */ broken?: boolean; /** Which names stand under it, where not as many as fit. */ every?: string[] }) {
  const id = useId().replace(/\W/g, "");
  // As wide as its longest number, which one a third as high may have, for the library measures them before the letters are there.
  const most = Math.max(0, ...rows.map((r) => series.reduce((n, s) => n + Number(r[s.id] ?? 0), 0))), wide = 14 + 8 * Math.max(...[most, most / 3, 10 * most / 9].map((n) => say(broken ? n : Math.ceil(n)).length));
  const names = { dataKey: "label", type: "category", tickLine: false, axisLine: false } as const, numbers = { type: "number", tickLine: false, axisLine: false, tickCount: 4, allowDecimals: broken, tickFormatter: say } as const;
  return (
    <ChartContainer config={configOf(series)}>
      <BarChart data={rows} layout={across ? "vertical" : "horizontal"} margin={{ top: 10, right: across ? 12 : 0, bottom: 0, left: 0 }} accessibilityLayer={false}>
        <defs>{series.filter((s) => s.hatched).map((s) => <Hatch key={s.id} id={`${id}${s.id}`} colour={s.colour} />)}</defs>
        <CartesianGrid vertical={across} horizontal={!across} stroke="var(--p6)" />
        {across ? <><XAxis {...numbers} /><YAxis {...names} width={104} /></> : <><XAxis {...names} minTickGap={28} {...(every && { ticks: every, interval: 0 })} /><YAxis {...numbers} width={wide} /></>}
        {near(series, say)}
        {series.map((s) => <Bar key={s.id} dataKey={s.id} stackId="all" fill={s.hatched ? `url(#${id}${s.id})` : s.colour} stroke="var(--raised)" strokeWidth={1} radius={2} maxBarSize={24} />)}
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
        <Area dataKey="value" type="monotone" stroke="var(--indigo)" strokeWidth={2} fill="var(--indigo)" fillOpacity={0.1} dot={false} activeDot={false} />
      </AreaChart>
    </ChartContainer>
  );
}

/** Parts of one whole, which stands in the middle. */
export function Ring({ parts, say, children }: { parts: (Series & { value: number })[]; say: Say; children: ReactNode }) {
  return (
    <div className="cp-ring">
      <ChartContainer config={configOf(parts)}>
        <PieChart accessibilityLayer={false}>
          <ChartTooltip isAnimationActive={false} content={<ChartTooltipContent hideLabel formatter={(value, id) => { const s = parts.find((x) => x.id === id); return s && <span className="cp-near"><i style={{ background: s.colour }} />{s.name}<b>{say(Number(value))}</b></span>; }} />} />
          <Pie data={parts.map((s) => ({ id: s.id, value: s.value, fill: s.colour }))} dataKey="value" nameKey="id" innerRadius="70%" outerRadius="100%" startAngle={90} endAngle={-270} stroke="var(--raised)" strokeWidth={2} />
        </PieChart>
      </ChartContainer>
      <span className="cp-hole">{children}</span>
    </div>
  );
}
