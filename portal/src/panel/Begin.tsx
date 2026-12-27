import { useRouter } from "@tanstack/react-router";
import { KeyRound } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Button, buttonVariants } from "@portal/ui/button";
import { Input } from "@portal/ui/input";
import { askPasskey, beginSession, openLink, type Shut } from "../api/begin";
import { demo } from "../api/demo";
import type { SetUpPasskey } from "../api/panel";
import { LegalLinks } from "../gate/Legal";
import { Came, useGone } from "../gate/Passkey";
import { forgetSecret, secretNow, takeSecret } from "../gate/returned";
import { Mark, Story } from "../gate/Story";
import { canPasskey, makePasskey, type Without } from "../gate/webauthn";
import { useOnlyHere } from "../shell/onlyHere";
import { signedOut } from "../shell/session";
import { Waiting } from "../shell/states";
import { settle } from "../you/keyboard";
import { p } from "./words";
import "./panel.css";

/** What is known of the link: still asked, what it opens, or why it opens nothing. `none`: there was no secret in the address. */
type Link = { at: "asked" } | { at: "open"; name: string } | { at: Shut | "none" };

/** For the first person of a new Nora, who is not signed in and has nothing to sign in with yet (docs/design/system/connections.md, Set-up from nothing). The link's secret is in memory alone and used up only by the last step. It stays for as long as this page can still use it, and no longer. */
export default function Begin() {
  const [link, setLink] = useState<Link>(() => ({ at: secretNow() ? "asked" : "none" })), box = useRef<HTMLDivElement>(null);
  const [name, setName] = useState(""), [wrong, setWrong] = useState(false), [opened, setOpened] = useState<SetUpPasskey | null>(null), [busy, setBusy] = useState(false), [came, setCame] = useState<Without | "away" | null>(null);
  /** What the device made. It makes one only once, so where Nora did not answer the very same is sent again. */
  const [made, setMade] = useState<unknown>(null), id = useId(), { history } = useRouter(), waits = useGone();
  useOnlyHere(link.at === "open");
  const anew = (at: Link & { at: Shut | "none" | "asked" }) => { setOpened(null); setMade(null); setCame(null); setLink(at); };
  // Only where nobody could say whether it is good the same one is asked for again.
  const shut = (at: Shut | "none") => { if (at !== "away") forgetSecret(); anew({ at }); };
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
    void openLink({ secret }).then((it) => { if (left) return; if (typeof it === "string") shut(it); else setLink({ at: "open", name: it.name }); });
    return () => { left = true; };
  }, [link]);
  // Each step takes the place of the one before, and the keyboard goes along.
  const step = opened ? "passkey" : link.at, first = useRef(true);
  useEffect(() => { if (first.current || step === "asked") first.current = false; else settle(box.current?.querySelector<HTMLElement>("input, button") ?? box.current); }, [step]);

  const goOn = async (e: FormEvent) => {
    e.preventDefault();
    if (!name.trim()) { setWrong(true); return document.getElementById(id)?.focus(); }
    const secret = secretNow();
    if (!secret) return shut("none");
    setBusy(true);
    setCame(null);
    const it = await askPasskey({ secret, name: name.trim() });
    setBusy(false);
    if (typeof it !== "string") setOpened(it);
    else if (it === "away") setCame(it);
    else shut(it);
  };
  const make = async () => {
    setBusy(true);
    setCame(null);
    const gone = waits(), credential = made ?? await makePasskey(opened!.options, gone);
    if (gone.aborted) return;
    const secret = secretNow();
    if (!secret) { setBusy(false); return shut("none"); }
    if (typeof credential === "string") { setBusy(false); return setCame(credential as Without); }
    setMade(credential);
    const it = await beginSession({ secret, ceremony: opened!.ceremony, credential });
    setBusy(false);
    if (it === "away") return setCame(it);
    if (typeof it === "string") return shut(it);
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
            <h2>{p("begin.passkey", { name: name.trim() })}</h2>
            <p className="soft">{p("begin.passkeyNote")}</p>
            <Button size="lg" disabled={busy} onClick={() => void make()}><KeyRound aria-hidden="true" />{p(made ? "begin.send" : "begin.make")}</Button>
            <Came to={came} />
            {!made && <Button variant="ghost" disabled={busy} onClick={() => { setOpened(null); setCame(null); }}>{p("begin.back")}</Button>}
          </>
        ) : canPasskey() ? (
          <form onSubmit={(e) => void goOn(e)}>
            <p className="soft">{p("begin.for", { name: link.name })}</p>
            <label htmlFor={id}>{p("begin.name")}</label>
            <Input id={id} autoComplete="name" maxLength={80} aria-describedby={`${id}-note`} aria-invalid={wrong || undefined} value={name} onChange={(e) => { setName(e.target.value); setWrong(false); }} />
            {wrong ? <p id={`${id}-note`} role="alert" className="small danger">{p("begin.noName")}</p> : <p id={`${id}-note`} className="small soft">{p("begin.nameNote")}</p>}
            <Button type="submit" size="lg" disabled={busy}>{p("begin.on")}</Button>
            <Came to={came} />
          </form>
        ) : <p className="note">{p(isSecureContext ? "begin.old" : "begin.https")}</p>}
        <LegalLinks apart />
      </div>
    </main>
  );
}

/** Why it opens nothing, and what leads on. */
function Shuts({ at, onAgain }: { at: Shut | "none"; onAgain: () => void }) {
  return (
    <>
      <p className={at === "none" || at === "unserved" ? "soft" : "note"} role="status">{p(`begin.${at}`)}</p>
      {at === "used" && <p className="small soft">{p("begin.usedNote")}</p>}
      {at === "away" && <Button variant="outline" size="lg" onClick={onAgain}>{p("begin.again")}</Button>}
      {(at === "used" || at === "late") && <a href="/sign-in" data-slot="button" className={buttonVariants({ variant: "outline" })}>{p("begin.signIn")}</a>}
    </>
  );
}
