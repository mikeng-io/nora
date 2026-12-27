import { sampled } from "../api/demo";

/** Whether somebody may be sent to an address that Nora was given by somebody else: only where a browser opens it over https. The sample comes back to its own page. */
export const secure = (address: string) => URL.canParse(address) && (new URL(address).protocol === "https:" || (sampled && new URL(address).origin === location.origin));
