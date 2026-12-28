import { store } from "./store";

/** Whether the window has a shape, now and whenever that changes. */
export function shaped(query: string) {
  const asked = matchMedia(query), is = store(asked.matches);
  asked.addEventListener("change", () => is.set(asked.matches));
  return is;
}
/** Whether the places are behind one button at the thumb: on a phone, also one that is held sideways. */
export const onPhone = shaped("(max-width: 639px), (max-width: 1099px) and (max-height: 580px)");
