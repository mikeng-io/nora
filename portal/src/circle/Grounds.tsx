import { t } from "../i18n";
import { OneOf } from "../shell/OneOf";
import { ground, GROUNDS, setGround } from "./ground";

/** Whether the city stands up or lies flat. */
export default function Grounds() {
  return <OneOf label={t("ground.label")} value={ground.use()} onChoose={setGround} items={GROUNDS.map((g) => ({ value: g, label: t(`ground.${g}Short`), title: t(`ground.${g}`) }))} />;
}
