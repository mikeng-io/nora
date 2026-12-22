import { store } from "../shell/store";

/** Switches for the sample data, so each state a screen must show can be seen. */
export const demo = {
  offline: store(false),
  signalLost: store(false),
  locationDown: store(false),
  signedIn: store(true),
};
