/** A smooth line through every point that never rises above or falls below what was measured (Fritsch and Carlson's monotone cubic). */
export function curve(points: [number, number][]): string {
  const n = points.length;
  if (n < 2) return "";
  const slope = points.slice(1).map(([x, y], i) => (y - points[i]![1]) / (x - points[i]![0] || 1));
  const lean = points.map((_, i) => {
    const [a, b] = [slope[i - 1], slope[i]];
    if (a === undefined) return b!;
    if (b === undefined) return a;
    return a * b <= 0 ? 0 : (2 * a * b) / (a + b);
  });
  const at = (v: number) => Math.round(v * 100) / 100;
  return points.slice(1).reduce((d, [x, y], i) => {
    const [px, py] = points[i]!, third = (x - px) / 3;
    return `${d} C${at(px + third)} ${at(py + lean[i]! * third)} ${at(x - third)} ${at(y - lean[i + 1]! * third)} ${at(x)} ${at(y)}`;
  }, `M${at(points[0]![0])} ${at(points[0]![1])}`);
}
