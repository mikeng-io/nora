import { Link } from "@tanstack/react-router";
import { cn } from "cn";
import { ArrowRight, CircleDashed, CirclePause } from "lucide-react";
import { buttonVariants } from "@portal/ui/button";
import type { Step } from "../api/panel";
import { Head, Is } from "./parts";
import { p, pn } from "./words";

/** The steps of the first set-up, what each is for, and where one that is left is done. */
export function SetUp({ steps }: { steps: Step[] }) {
  const left = steps.filter((s) => s.state === "open").length;
  return (
    <>
      <Head title={p("page.set-up")} lede={p("lede.set-up")} />
      <p className="cp-left">{left ? pn("step.left", left) : p("step.allDone")}</p>
      <ol className="cp-steps">
        {[...steps].sort((a, b) => Number(b.state === "open") - Number(a.state === "open")).map(({ id, state }) => (
          <li key={id} data-state={state}>
            <span>
              <b>{p(`step.${id}`)}</b>
              <span className="small soft">{p(`step.${id}.note`)}</span>
              {state === "open" && (id === "passkey" || id === "own_account"
                ? <Link to="/you" search={{ view: "control" }} data-slot="button" className={cn(buttonVariants({ size: "sm" }))}>{p("step.toYou")}<ArrowRight className="i" aria-hidden="true" /></Link>
                : <span className="small">{p(id === "room" ? "step.inRoom" : "step.atHost")}</span>)}
            </span>
            {state === "done" ? <Is mood="ok">{p("step.done")}</Is> : state === "open" ? <Is mood="soft" mark={CircleDashed}>{p("step.open")}</Is> : <Is mood="soft" mark={CirclePause}>{p("step.aside")}</Is>}
          </li>
        ))}
      </ol>
    </>
  );
}
