import { t } from "../i18n";
import { OneOf } from "./OneOf";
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
