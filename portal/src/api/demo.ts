import { store } from "../shell/store";

/** Whether the sample answers. VITE_NORA_DATA=api calls Nora instead, and then nothing invented is shown. */
export const sampled = import.meta.env.VITE_NORA_DATA !== "api";

/** Switches for the sample data, so each state a screen must show can be seen. */
export const demo = {
  offline: store(false),
  signalLost: store(false),
  locationDown: store(false),
  signedIn: store(true),
};
