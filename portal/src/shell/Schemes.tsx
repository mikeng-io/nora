import { ToggleGroup, ToggleGroupItem } from "@portal/ui/toggle-group";
import { t } from "../i18n";
import { night, setNight, setTheme, theme, type Night, type Theme } from "./theme";

export function ThemeSwitch() {
  const current = theme.use();
  const options: Theme[] = ["auto", "light", "dark"];
  return <OneOf label={t("settings.theme")} value={current} onChoose={setTheme} items={options.map((o) => ({ value: o, label: t(`settings.theme.${o}`) }))} />;
}

/** Which dark it is, when it is dark. */
export function NightSwitch() {
  const current = night.use();
  const options: Night[] = ["black", "navy"];
  return <OneOf label={t("settings.night")} value={current} onChoose={setNight} items={options.map((o) => ({ value: o, label: t(`settings.night.${o}`) }))} />;
}

/** A few to choose one from, of which one is always chosen: pressing it again chooses nothing, and Tab comes to it alone. */
function OneOf<T extends string>({ label, value, items, onChoose }: { label: string; value: T; items: { value: T; label: string }[]; onChoose: (to: T) => void }) {
  return (
    <ToggleGroup aria-label={label} value={[value]} onValueChange={([to]) => { if (to) onChoose(to as T); }}>
      {items.map((i) => <ToggleGroupItem key={i.value} value={i.value} tabIndex={i.value === value ? 0 : -1}>{i.label}</ToggleGroupItem>)}
    </ToggleGroup>
  );
}
