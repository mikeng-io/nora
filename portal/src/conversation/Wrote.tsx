import { t } from "../i18n";
import { talk } from "./state";

/** The mark that she has written, on whatever opens the conversation. */
export const Wrote = () => (talk.wrote.use() ? <i className="wrote" role="img" aria-label={t("talk.wrote")} /> : null);
