import { useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound, Smartphone } from "lucide-react";
import { useState } from "react";
import { flushSync } from "react-dom";
import { api, needsProof, SignedOut, type Schemas } from "../api/client";
import type { Act } from "../api/proposed";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import { AppCode } from "../gate/AppCode";
import { Came, useGone, type End } from "../gate/Passkey";
import { canPasskey, makePasskey } from "../gate/webauthn";
import { parts, t, type MessageKey } from "../i18n";
import { useOnlyHere } from "../shell/onlyHere";
import { Row } from "../shell/panes";
import { withProof } from "../shell/proof";
import { session } from "../shell/session";
import { Held } from "../threads/ReadNotice";
import { clock } from "../time";
import { settle, useActHere } from "./keyboard";
import { Ask, Part, Rows, useEachHere } from "./parts";
import { Button } from "@portal/ui/button";
import { Input } from "@portal/ui/input";

type Proof = Schemas["ProofItem"];
type Opened = Schemas["sign_in.new-proof.response"];

const WHY: Partial<Record<string, MessageKey>> = { last_proof: "you.lastProof", proof_refused: "you.proofRefused" };
const nameOf = (p: Proof) => p.label ?? t(p.kind === "passkey" ? "you.onePasskey" : "you.app");

/** What adds one, opened with Nora. She wants fresh proof for that already, so no device makes one that is then refused. */
async function open(kind: Proof["kind"]): Promise<Act & { opened?: Opened }> {
  const { data, error, response } = await api.POST("/v1/sign-in/new-proof", { body: { kind } });
  if (response.status === 401) throw new SignedOut();
  if (data) return { outcome: "complete", opened: data };
  return needsProof(error) ?? { outcome: response.status === 403 ? "rejected" : "unavailable" };
}

/** What they prove themselves with: passkeys, which also sign in, and an authenticator app, which does not. One is there only once Nora says so. */
export function Proofs() {
  const proofs = useQuery(q.proofs), ways = useQuery(q.ways), client = useQueryClient();
  /** The one that is asked about, and whether it still is; false once they kept it. */
  const [asked, setAsked] = useState<{ id: string; now: boolean } | null>(null);
  /** What is being added, with what Nora opened for it. It goes with the page, and is written nowhere. */
  const [adding, setAdding] = useState<{ kind: Proof["kind"]; opened: Opened } | null>(null);
  useOnlyHere(!!adding);
  const [added, setAdded] = useState(false);
  const { each, under, failure } = useEachHere(WHY);
  const begin = useActHere();
  const again = () => Promise.all([q.proofs, q.sessions].map(({ queryKey }) => client.invalidateQueries({ queryKey })));

  const remove = async (id: string, leaving: () => () => void) => {
    const away = leaving();
    const done = await each(id, (person) => withProof(async () => {
      const said = await submit("/v1/management/operations", person, { kind: "remove_proof", subject: id });
      // It is gone already, which is what was asked for.
      return said.reason === "no_such_proof" ? { outcome: "complete" } : said;
    }));
    if (done) away();
    else setAsked({ id, now: false });
    await again();
  };
  const add = async (kind: Proof["kind"]) => {
    setAdded(false);
    let opened: Opened | undefined;
    if (await begin.act(() => withProof(async () => { const said = await open(kind); opened = said.opened; return said; })) && opened) setAdding({ kind, opened });
  };
  const ended = async (opened: Opened, done: boolean) => {
    const were = new Set(list?.map((p) => p.id)), kind = adding?.kind;
    // Another may be open by the time that the answer to one comes, and stays.
    flushSync(() => { setAdding((is) => (is?.opened === opened ? null : is)); setAdded(done); });
    if (!done) return settle(document.getElementById(`add-${kind}`));
    await again();
    const it = client.getQueryData(q.proofs.queryKey)?.payload?.items.find((p) => !were.has(p.id));
    // Only a list that is folded does not show it.
    setTimeout(() => settle((it && document.getElementById(`k-${it.id}`)?.closest(".row1")?.querySelector("button")) || document.getElementById("proofs")));
  };

  const list = proofs.data?.payload?.items, byPasskey = !!ways.data?.passkey;
  return (
    <Part id="proofs" title={t("you.passkeys")} note={t("you.passkeysNote")}>
      {failure}
      <Held read={proofs} what={t("read.passkeys")} none={t("you.noPasskeys")}>{({ items }) => (
        <Rows of={items}>{(p, leaving) => (
          <>
            <Row mark={p.kind === "passkey" ? <KeyRound className="i" aria-hidden="true" /> : <Smartphone className="i" aria-hidden="true" />} id={`k-${p.id}`} name={nameOf(p)}
              line={<>{parts([p.label && p.kind === "second_factor" && t("you.app"), t("you.added", { time: clock(p.added_at) })])}{!p.removable && <><br />{t(p.reason === "last_proof" ? "you.lastProof" : "you.removableUnknown")}</>}</>}>
              {p.removable && !(asked?.id === p.id && asked.now) && <Button variant="outline" size="sm" aria-describedby={`k-${p.id} k-${p.id}-line`} autoFocus={asked?.id === p.id} disabled={under.has(p.id)} onClick={() => setAsked({ id: p.id, now: true })}>{t("you.remove")}</Button>}
            </Row>
            {asked?.id === p.id && asked.now && <Ask note={t(p.kind === "passkey" ? "you.passkeyOffNote" : "you.appOffNote")} yes={t("you.passkeyOffConfirm")} no={t("you.keep")} busy={under.has(p.id)} onYes={() => void remove(p.id, leaving)} onNo={() => setAsked({ id: p.id, now: false })} />}
          </>
        )}</Rows>
      )}</Held>
      {added && <p className="small soft" role="status">{t("you.proofAdded")}</p>}
      {begin.failure}
      {adding?.kind === "passkey" && adding.opened.options && <NewPasskey key={adding.opened.ceremony} opened={adding.opened} options={adding.opened.options} ended={ended} anew={() => void add("passkey")} />}
      {adding?.kind === "second_factor" && <NewApp opened={adding.opened} ended={ended} />}
      {!adding && list && (
        <div className="ways">
          {byPasskey && canPasskey() && <Button variant="outline" id="add-passkey" disabled={begin.busy} onClick={() => void add("passkey")}><KeyRound className="i" aria-hidden="true" />{t("you.addPasskey")}</Button>}
          {!list.some((p) => p.kind === "second_factor") && <Button variant="outline" id="add-second_factor" disabled={begin.busy} onClick={() => void add("second_factor")}><Smartphone className="i" aria-hidden="true" />{t("you.addApp")}</Button>}
        </div>
      )}
      {!adding && byPasskey && !canPasskey() && <p className="small soft">{t("you.oldBrowser")}</p>}
    </Part>
  );
}

type Adding = { opened: Opened; ended: (opened: Opened, done: boolean) => Promise<void> };
/** Whoever left it wants nothing sent any more, and neither may it go out for the one who is there after them. */
const LEFT: Act = { outcome: "denied", reason: "left" };

/** Asks the device for a passkey on a press of its own, for some browsers open their window for nothing else. */
function NewPasskey({ opened, options, ended, anew }: Adding & { options: object; anew: () => void }) {
  const [label, setLabel] = useState("");
  /** What the device made. It makes one only once, so where Nora did not answer the very same is sent again. */
  const [made, setMade] = useState<Schemas["PasskeyCreation"] | null>(null);
  const [came, setCame] = useState<"left" | "known" | "cannot" | null>(null);
  const [waits, setWaits] = useState(false);
  /** Nora did not take it. What was opened may be used up, so only a new beginning leads on. */
  const [over, setOver] = useState(false);
  const { act, busy, failure } = useActHere(WHY), waiting = useGone();
  const make = async () => {
    const gone = waiting(), { person: who } = session.get();
    setCame(null);
    let credential = made;
    if (!credential) {
      setWaits(true);
      const answer = await makePasskey(options, gone);
      setWaits(false);
      if (typeof answer === "string") return setCame(answer);
      setMade((credential = answer));
    }
    const shown = credential, word = label.trim();
    let refused = false;
    const done = await act((person) => withProof(async () => {
      if (gone.aborted || person !== who) return LEFT;
      const said = await submit("/v1/management/operations", person, { kind: "add_proof", subject: opened.ceremony, credential: shown, code: null, label: word || null });
      refused = said.outcome === "rejected";
      return said;
    }));
    if (done) await ended(opened, true);
    else setOver(refused);
  };
  return (
    <form className="adding swap" onSubmit={(e) => (e.preventDefault(), over ? anew() : void make())}>
      <p className="small">{t("you.passkeyHow")}</p>
      <div className="field">
        <label htmlFor="k-word">{t("you.passkeyWord")}</label>
        <Input id="k-word" autoFocus maxLength={64} autoComplete="off" placeholder={t("you.passkeyWordSuch")} value={label} disabled={!!made} onChange={(e) => setLabel(e.target.value)} />
      </div>
      <Came to={came} />
      {failure}
      <div className="ways">
        <Button type="submit" disabled={waits || busy}>{t(waits ? "proof.waits" : over ? "you.addAnew" : made ? "lost.again" : "you.passkeyMake")}</Button>
        <Button variant="ghost" onClick={() => void ended(opened, false)}>{t("you.addLeave")}</Button>
      </div>
    </form>
  );
}

/** Four at a time, as somebody types it into an app. */
const inFours = (secret: string) => secret.replace(/(.{4})(?=.)/g, "$1 ");

/** The app's secret, as a picture and as letters. Both are on the page only until the app is added or this is left. */
function NewApp({ opened, ended }: Adding) {
  const { act } = useActHere(), waiting = useGone();
  const check = async (code: string): Promise<End | "left"> => {
    let reason: string | undefined;
    const gone = waiting(), { person: who } = session.get();
    const done = await act(async (person) => {
      const said = await withProof(async () => gone.aborted || person !== who ? LEFT : submit("/v1/management/operations", person, { kind: "add_proof", subject: opened.ceremony, credential: null, code, label: null }));
      reason = said.reason;
      return said;
    });
    return done ? "in" : reason === "proof_refused" ? "refused" : reason === "left" ? "left" : "away";
  };
  return (
    <div className="adding swap">
      <p className="small">{t("you.appHow")}</p>
      {opened.qr?.startsWith("data:image/") && <img className="qr" src={opened.qr} alt={t("you.appPicture")} />}
      {opened.secret && <p className="small">{t("you.appSecret")}<br /><span className="mono secret">{inFours(opened.secret)}</span></p>}
      <AppCode go={t("you.appAdd")} check={check} done={() => ended(opened, true)} />
      <Button variant="ghost" onClick={() => void ended(opened, false)}>{t("you.addLeave")}</Button>
    </div>
  );
}
