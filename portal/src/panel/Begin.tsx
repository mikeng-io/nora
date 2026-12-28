import { useRouter } from "@tanstack/react-router";
import { KeyRound } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Button, buttonVariants } from "@portal/ui/button";
import { Input } from "@portal/ui/input";
import { askPasskey, beginSession, NAME_MOST, openLink, type No } from "../api/begin";
import type { Schemas } from "../api/client";
import { demo } from "../api/demo";
import { LegalLinks } from "../gate/Legal";
import { Came, useGone } from "../gate/Passkey";
import { forgetSecret, secretNow, takeSecret } from "../gate/returned";
import { Mark, Story } from "../gate/Story";
import { canPasskey, makePasskey, type Without } from "../gate/webauthn";
import { useOnlyHere } from "../shell/onlyHere";
import { signedOut } from "../shell/session";
import { Waiting } from "../shell/states";
import { sentences } from "../status/words";
import { settle } from "../you/keyboard";
import { p } from "./words";
import "./panel.css";

/** Why the page has no use for a link. `none`: there was no secret in the address. `perhaps`: it is over, and the last step may have gone through before, when no answer came. */
type Shut = Exclude<No, "refused"> | "none" | "perhaps";
/** What is known of the link: still asked, what it opens, or why it opens nothing. */
type Link = { at: "asked" } | { at: "open"; name: string } | { at: Shut };

/** For the first person of a new Nora, who is not signed in and has nothing to sign in with yet (docs/design/system/connections.md, Set-up from nothing). The link's secret is in memory alone and used up only by the last step. It stays for as long as this page can still use it, and no longer. */
export default function Begin() {
  const [link, setLink] = useState<Link>(() => ({ at: secretNow() ? "asked" : "none" })), box = useRef<HTMLDivElement>(null);
  const [name, setName] = useState(""), [wrong, setWrong] = useState(false), [opened, setOpened] = useState<Schemas["sign_in.set-up-passkey.response"] | null>(null), [busy, setBusy] = useState(false), [came, setCame] = useState<Without | "away" | "refused" | null>(null);
  /** What the device made. It makes one only once, so where Nora did not answer the very same is sent again. */
  const [made, setMade] = useState<Schemas["PasskeyCreation"] | null>(null), id = useId(), { history } = useRouter(), waits = useGone();
  useOnlyHere(link.at === "open");
  const anew = (at: Link & { at: Shut | "asked" }) => { setOpened(null); setMade(null); setCame(null); setLink(at); };
  // Only where nobody could say whether it is good the same one is asked for again.
  const shut = (at: Shut) => { if (at !== "away") forgetSecret(); anew({ at }); };
  useEffect(() => {
    // Pasted into the address of this very page the link loads nothing anew.
    const again = () => { if (takeSecret()) anew({ at: "asked" }); };
    // A browser may keep a page that was left, as it was, for whoever goes back to it.
    const left = () => { if (secretNow()) shut("none"); };
    addEventListener("hashchange", again);
    addEventListener("pagehide", left);
    return () => { removeEventListener("hashchange", again); removeEventListener("pagehide", left); };
  }, []);
  useEffect(() => {
    const secret = secretNow();
    if (link.at !== "asked" || !secret) return;
    let left = false;
    void openLink({ secret }).then((it) => { if (left) return; if (typeof it === "string") shut(it === "refused" ? "used" : it); else setLink({ at: "open", name: it.name }); });
    return () => { left = true; };
  }, [link]);
  // Each step takes the place of the one before, and the keyboard goes along.
  const step = opened ? "passkey" : link.at, first = useRef(true);
  useEffect(() => { if (first.current || step === "asked") first.current = false; else settle(box.current?.querySelector<HTMLElement>("input, button") ?? box.current); }, [step]);

  const goOn = async (e: FormEvent) => {
    e.preventDefault();
    const called = named(name);
    if (!called) { setWrong(true); return document.getElementById(id)?.focus(); }
    const secret = secretNow();
    if (!secret) return shut("none");
    setBusy(true);
    setCame(null);
    const it = await askPasskey({ secret, name: called });
    setBusy(false);
    if (typeof it !== "string") setOpened(it);
    else if (it === "away" || it === "refused") setCame("away");
    else shut(it);
  };
  const make = async () => {
    setBusy(true);
    setCame(null);
    const gone = waits(), credential = made ?? await makePasskey(opened!.options, gone);
    if (gone.aborted) return;
    const secret = secretNow();
    if (!secret) { setBusy(false); return shut("none"); }
    if (typeof credential === "string") { setBusy(false); return setCame(credential); }
    setMade(credential);
    const it = await beginSession({ secret, ceremony: opened!.ceremony, credential });
    setBusy(false);
    if (it === "away") return setCame(it);
    // Another one takes a beginning of its own, for this one was made for what is refused now.
    if (it === "refused") { setMade(null); setOpened(null); return setCame(it); }
    if (typeof it === "string") return shut(it === "used" && made ? "perhaps" : it);
    forgetSecret();
    // Whoever was here before, this one starts from nothing, and Back leads to no form that is done with.
    signedOut();
    demo.signedIn.set(true);
    history.replace("/panel/set-up");
  };

  return (
    <main className="gate split">
      <Story title={p("begin.title")} gist={p("begin.gist")} lines={[p("begin.1"), p("begin.2"), p("begin.3"), p("begin.4")]} from={opened ? 1 : 0} />
      <div className="box cp-begin" ref={box} tabIndex={-1}>
        <Mark />
        {link.at === "asked" ? <Waiting what={p("begin.what")} /> : link.at !== "open" ? <Shuts at={link.at} onAgain={() => setLink({ at: "asked" })} /> : opened ? (
          <>
            <h2>{p("begin.passkey", { name: named(name) })}</h2>
            <p className="soft">{p("begin.passkeyNote")}</p>
            <Button size="lg" disabled={busy} onClick={() => void make()}><KeyRound aria-hidden="true" />{p(made ? "begin.send" : "begin.make")}</Button>
            <Came to={came} />
            {!made && <Button variant="ghost" disabled={busy} onClick={() => { setOpened(null); setCame(null); }}>{p("begin.back")}</Button>}
          </>
        ) : canPasskey() ? (
          <form onSubmit={(e) => void goOn(e)}>
            <p className="soft">{p("begin.for", { name: link.name })}</p>
            <label htmlFor={id}>{p("begin.name")}</label>
            <Input id={id} autoComplete="name" maxLength={NAME_MOST} aria-describedby={`${id}-note`} aria-invalid={wrong || undefined} value={name} onChange={(e) => { setName(e.target.value); setWrong(false); }} />
            {wrong ? <p id={`${id}-note`} role="alert" className="small danger">{p("begin.noName")}</p> : <p id={`${id}-note`} className="small soft">{p("begin.nameNote")}</p>}
            <Button type="submit" size="lg" disabled={busy}>{p("begin.on")}</Button>
            {came === "refused" ? <p className="note bad" role="alert">{p("begin.refused")}</p> : <Came to={came} />}
          </form>
        ) : <p className="note">{p(isSecureContext ? "begin.old" : "begin.https")}</p>}
        <LegalLinks apart />
      </div>
    </main>
  );
}

/** A name as Nora takes it: what is no letter and came along with a paste is not part of it. */
const named = (typed: string) => typed.replace(/[\x00-\x1f\x7f]+/g, " ").trim();

/** Why it opens nothing, and what leads on. */
function Shuts({ at, onAgain }: { at: Shut; onAgain: () => void }) {
  return (
    <>
      <p className={at === "none" || at === "unserved" ? "soft" : "note"} role="status">{p(`begin.${at}`)}</p>
      {(at === "used" || at === "perhaps") && <p className="small soft">{sentences([at === "used" && p("begin.madeNote"), p("begin.another")])}</p>}
      {at === "away" && <Button variant="outline" size="lg" onClick={onAgain}>{p("begin.again")}</Button>}
      {(at === "used" || at === "perhaps" || at === "late") && <a href="/sign-in" data-slot="button" className={buttonVariants({ variant: "outline" })}>{p("begin.signIn")}</a>}
    </>
  );
}
