// Where one connection is by itself: the one place that makes its address, and reads it back.
import { priceName, toldApart } from "./names";
import { addressOf } from "./pages";

/** The services that this release knows by themselves (nora/app/known_services.py), and the sample's one more: a provider of models that her settings call the same must not share its address. */
const SERVICES = new Set(["telegram", "discord", "whatsapp", "signal", "instagram", "tavily", "exa", "google-maps", "life360", "threads", "models"]);

/**
 * A connection's short name in an address. A service has its own, with hyphens (`google-maps`), and a provider of models the one in her
 * settings (`openrouter`). What isn't plain in an address is told as a model's price is (./names.ts), and so is a provider that is
 * called as a service is, so that no two have the same.
 */
export function slugOfWay(id: string): string {
  if (!id.startsWith("models.")) return priceName(id.replaceAll("_", "-"));
  const provider = id.slice("models.".length);
  return SERVICES.has(provider) ? toldApart(provider, id) : priceName(provider);
}
export const addressOfWay = (id: string) => `${addressOf("connections")}/${slugOfWay(id)}`;
