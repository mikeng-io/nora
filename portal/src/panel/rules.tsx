import type { ReactNode } from "react";
import { p, type Word } from "./words";

/** The rules that a setting can break, by the sentence in which Nora names them (nora/app/settings.py). She has them in English alone. */
const RULES: Record<string, Word> = {
  "The host's file has no provider of this name.": "rule.provider", "She needs a model provider.": "rule.needsProvider", "She needs a main model.": "rule.needsModel",
  "The host's file sends one of her jobs to a provider without saying which model.": "rule.route", "Looking at pictures is switched on and needs a model.": "rule.looking",
  "The provider does not take the pictures, sound or videos it would get.": "rule.media", "Something that is switched on does not run at this kind of provider.": "rule.kind",
  "The host's file switches on a network that needs reading social networks.": "rule.social", "A model may not check what it wrote itself.": "rule.check", "The provider has no model of this name.": "rule.model",
  "The provider knows this model by a longer name.": "rule.longer", "The provider does not offer this model in its Region.": "rule.region", "The model does not think this much or this little.": "rule.effort",
  "The model cannot think this much and use her tools.": "rule.tools", "The model does not take answers as long as the host's file allows.": "rule.long", "The model does not take the temperature in the host's file.": "rule.temperature",
};
/** A rule in the reader's language, and in Nora's own words where the page does not know it. */
export const ruled = (rule: string | null | undefined): ReactNode => (!rule ? null : RULES[rule] ? p(RULES[rule]) : <span lang="en">{rule}</span>);
