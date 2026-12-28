// Why a part of her is as it is. It is said where that is told, and not in the menu, so it comes with those pages.
import { t } from "../i18n";
import { s } from "./said";
import type { HealthPart } from "./vitals";
import { known, nameOf, platformOf, sentences } from "./words";

/** What it means for people that a part is as it is, and why. `theirs`: whether whoever reads it has the way beside it to where it is mended. It is then asked of them, and of whoever runs Nora otherwise. */
export function meaning({ id, state, reason }: Pick<HealthPart, "id" | "state" | "reason">, theirs = false): string {
  const name = nameOf({ id });
  if (state === "ok") return "";
  if (reason === "not_asked") return t("status.means.yet");
  if (state === "unknown") return t("status.means.unknown");
  const says = platformOf(id) ? t(`status.means.platform.${state}`, { name }) : state === "degraded" ? t("status.means.slow") : t(known(id) ? `status.means.${id}` : "status.means.other");
  if (id === "model" && reason === "refused") return sentences([says, t("status.reason.turnedAway")]);
  return sentences([says, reason && (theirs && (reason === "signed_out" || reason === "refused") ? s(`yours.${reason}`) : t(`status.reason.${reason}`))]);
}
