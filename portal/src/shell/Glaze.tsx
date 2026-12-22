import { Glass } from "glisse";
import type { ComponentProps } from "react";

/** A large sheet of frosted glass. It does not bend what lies behind it as the small controls do: over a map in motion that takes half the frames. */
export const Glaze = (props: ComponentProps<typeof Glass>) => <Glass variant="regular" data-glisse-refraction="off" {...props} />;
