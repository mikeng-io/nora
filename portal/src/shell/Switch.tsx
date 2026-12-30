import type { ComponentProps } from "react";
import { Switch as BaseSwitch } from "@portal/ui/switch";

/** The official shadcn/ui switch rendered as a native `<button type="button">` so labels, forms and tests address it consistently. */
export function Switch(props: Omit<ComponentProps<typeof BaseSwitch>, "nativeButton" | "render">) {
  return <BaseSwitch nativeButton render={<button type="button" />} {...props} />;
}
