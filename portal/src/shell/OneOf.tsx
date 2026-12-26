import { ToggleGroup, ToggleGroupItem } from "@portal/ui/toggle-group";

/** A few to choose one from, of which one is always chosen: pressing it again chooses nothing, and Tab comes to it alone. */
export function OneOf<T extends string>({ label, value, items, onChoose }: { label: string; value: T; items: { value: T; label: string; title?: string }[]; onChoose: (to: T) => void }) {
  return (
    <ToggleGroup aria-label={label} value={[value]} onValueChange={([to]) => { if (to) onChoose(to as T); }}>
      {items.map((i) => <ToggleGroupItem key={i.value} value={i.value} title={i.title} tabIndex={i.value === value ? 0 : -1}>{i.label}</ToggleGroupItem>)}
    </ToggleGroup>
  );
}
