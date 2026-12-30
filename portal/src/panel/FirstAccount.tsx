import { ArrowRight } from "lucide-react";
import type { Step } from "../api/panel";
import { PanelLink, panelLink } from "./link";
import { Brought, OwnAccount } from "./OwnAccount";
import { usePages } from "./pages";
import { p } from "./words";
import "./panel.css";

/** One's first chat account on one's own page, for somebody who has none and looks after something of hers: the same as the step of her set-up. `none`: whether there is still none. */
export default function FirstAccount({ none }: { none: boolean }) {
  const { told, steps, pages } = usePages(), step = (id: Step["id"]) => steps.data?.payload?.items.find((s) => s.id === id);
  return (
    <>
      <Brought keys />
      {none && pages && steps.isFetched && (step("own_account")?.at_host ? <p className="soft">{p("own.why.linking_not_set_up")}</p> : step("account") && step("account")!.state !== "done" ? <NoneYet may={told.keys} /> : <OwnAccount may={told.keys} />)}
    </>
  );
}

/** She has no account herself, so there is nobody to write to. */
export const NoneYet = ({ may }: { may: boolean }) => <p className="note"><span>{p("own.noAccount")}{may && <> <PanelLink className="cp-go" to={panelLink("set-up", "account")}>{p("own.toAccount")}<ArrowRight className="i" aria-hidden="true" /></PanelLink></>}</span></p>;
