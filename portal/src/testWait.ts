import { act } from "react";

/** Checks once React is done. A check that fails inside `act` throws away what React had queued, so what was to come never would. */
export const onceDone = async (check: () => unknown) => {
  await act(async () => {});
  await check();
};
