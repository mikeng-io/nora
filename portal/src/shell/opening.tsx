import { useLayoutEffect } from "react";

const of = document.documentElement.dataset;

/** Whether the shape that opening.js showed before the app was here still stands. */
export const opening = () => "opening" in of;

/** Takes it away. Mounted with whatever is drawn in its place, so that nothing is empty in between. */
export function Opened() {
  useLayoutEffect(() => { delete of.opening; delete of.dock; }, []);
  return null;
}
