/** How often something held, as knots on a thread: one for each time, up to eight. Words beside it say the number. */
export function Knots({ count, how }: { count: number; how: "holding" | "new" | "weakened" }) {
  const shown = Math.min(count, 8);
  return (
    <svg className={`knots ${how}`} viewBox={`0 0 ${shown * 18 + 22} 14`} style={{ width: shown * 18 + 22 }} aria-hidden="true">
      <path d={`M0 7 H${shown * 18 + 22}`} />
      {Array.from({ length: shown }, (_, i) => <circle key={i} cx={i * 18 + 10} cy="7" r="4.5" style={{ animationDelay: `${120 + i * 70}ms` }} />)}
    </svg>
  );
}
