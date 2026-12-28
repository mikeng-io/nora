// Where one connection is by itself: the one place that makes its address, and reads it back.
import { addressOf } from "./pages";

/** The services that this release knows by themselves (nora/app/known_services.py), and the sample's one more: a provider of models that her settings call the same must not share its address. */
const SERVICES = new Set(["telegram", "discord", "whatsapp", "signal", "instagram", "tavily", "exa", "google-maps", "life360", "threads", "models"]);

/**
 * A connection's short name in an address: a-z, 0-9 and hyphens. Her own name for one is not fit for that (`google_maps`, `models.openrouter`).
 * No two have the same: what can't be shortened without that is spelled out behind `id-`, each other sign as its number between hyphens.
 */
export function slugOfWay(id: string): string {
  const provider = id.startsWith("models.") ? id.slice("models.".length) : null;
  const short = provider ?? id.replaceAll("_", "-");
  const fits = provider === null ? /^[a-z0-9]+(_[a-z0-9]+)*$/.test(id) : /^[a-z0-9]+(-[a-z0-9]+)*$/.test(provider) && !SERVICES.has(provider);
  return fits && !short.startsWith("id-") ? short : `id-${[...id].map((sign) => (/[a-z0-9]/.test(sign) ? sign : `-${sign.codePointAt(0)!.toString(16)}-`)).join("")}`;
}
export const addressOfWay = (id: string) => `${addressOf("connections")}/${slugOfWay(id)}`;
