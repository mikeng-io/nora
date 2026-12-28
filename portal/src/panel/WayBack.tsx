import { Link } from "@tanstack/react-router";
import { ArrowLeft } from "lucide-react";
import type { PageName } from "./names";
import { addressOf } from "./pages";
import { useCameFrom } from "./view";
import { p } from "./words";

/** The way back from one thing to the list that it is in, which is then as it was when it led here. */
export const WayBack = ({ to }: { to: PageName }) => <Link to={addressOf(to) as never} search={useCameFrom(addressOf(to)) as never} className="cp-back-to"><ArrowLeft className="i" aria-hidden="true" />{p(`page.${to}`)}</Link>;
