import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@portal/ui/select";

/** The units somebody looks after, to choose one from. By itself, for its code is larger than the page's and few look after more than two. */
export function UnitList({ says, items, value, onChoose }: { says: string; items: { value: string; label: string }[]; value: string; onChoose: (id: string) => void }) {
  return (
    <Select items={items} value={value} onValueChange={(to) => { if (to) onChoose(to); }}>
      <SelectTrigger aria-label={says}><SelectValue /></SelectTrigger>
      <SelectContent>{items.map((i) => <SelectItem key={i.value} value={i.value}>{i.label}</SelectItem>)}</SelectContent>
    </Select>
  );
}
