import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link2 } from "lucide-react";
import { lazy, Suspense, useEffect, useId, useReducer, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { Unserved, type Schemas } from "../api/client";
import { q } from "../api/queries";
import type { Act } from "../api/proposed";
import { submit } from "../api/submit";
import { holdsText, unsent } from "../conversation/unsent";
import { Brand } from "../gate/Brand";
import { codesTo } from "../gate/CodeSteps";
import { Provider, providersOf } from "../gate/Provider";
import { t, type MessageKey } from "../i18n";
import { nowMs, pace } from "../now";
import { Pane, Row } from "../shell/panes";
import { isChat, platformName } from "../shell/people";
import { askProof, withProof } from "../shell/proof";
import { session, useManages } from "../shell/session";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import { settle, useActHere } from "./keyboard";
import { forgetCode, forgetUsed, showCode, useCode } from "./linkcode";
import { Ask, leave } from "./parts";
import { Button } from "@portal/ui/button";
import { Input } from "@portal/ui/input";

/** What it takes to bring the first one: few ever have none, so it comes with them alone, and brings the words of the control panel along. */
const First = lazy(() => import("../panel/FirstAccount"));

type Account = Schemas["AccountItem"];
type Link = Schemas["LinkItem"];
const DOOR = "/v1/management/operations";
/** What she says of these operations; of the others at that door she says less. */
const told = (payload: unknown) => payload as Schemas["ManagementOperationItem"] | undefined;

const WHY: Partial<Record<string, MessageKey>> = {
  no_such_code: "link.noCode", own_code: "link.ownCode", account_brought_in: "link.broughtIn", no_such_link: "link.gone", link_lapsed: "link.gone", stale_revision: "link.changed", carried_on: "link.carriedOn",
  account_not_proved: "link.why.account_not_proved", second_factor_needed: "link.why.second_factor_needed", linking_not_set_up: "link.why.linking_not_set_up", account_not_linkable: "link.why.account_not_linkable", link_code_lapsed: "link.codeOver",
};
/** These hold for every account of theirs alike, so they are said once. */
const FOR_ALL = ["linking_not_set_up", "second_factor_needed"] as const;

const called = ({ platform, label }: { platform: string; label?: string | null }) => [platformName(platform), label].filter(Boolean).join(" ");

type Ways = Schemas["sign_in.ways.response"];
/** Whether an account there is a way into this app. */
const opens = (platform: string, ways: Ways) => [...codesTo(ways.code_platforms), ...providersOf(ways.providers)].some((p) => p === platform);

/** Whether they surely get back in once one account is unlinked. Nora takes what was added through it along, and does not say of a proof
    where it came from. Only the last passkey of somebody who looks after something surely stays. What is not known counts as no. */
const backIn = (left: Account[], ways: Ways | undefined, proofs: Schemas["ProofItem"][] | undefined) => !!ways
  && (left.some((a) => opens(a.platform, ways)) || (ways.passkey && !!proofs?.some((p) => p.kind === "passkey" && p.reason === "last_proof")));

/** Whether both said yes, so that Nora is linking them or has done so. */
const bothAgreed = ({ state, asked, brought }: Link) => state === "finishing" || (asked.approved && brought.approved);

/** What became of a request that is not open any more. */
type Closed = { how: "linked" | "lapsed" | "closed" | "unknown"; other: string };

/** Says of a request that is gone what became of it, as far as Nora tells: she lists only those that are open, but an account
    that was linked is among theirs from then on. */
function useClosed(open: Link[] | undefined, accounts: Account[] | undefined) {
  const client = useQueryClient(), [closed, setClosed] = useState<Closed | null>(null), note = useRef<HTMLParagraphElement>(null);
  /** Each open request, with the accounts that were theirs when it was first seen. */
  const seen = useRef(new Map<string, { link: Link; had: Set<string> }>());
  const tell = (it: Closed) => { flushSync(() => setClosed(it)); settle(note.current); };
  useEffect(() => {
    if (!open) return;
    for (const link of open) if (accounts) seen.current.set(link.id, { link, had: seen.current.get(link.id)?.had ?? new Set(accounts.map((a) => a.id)) });
    for (const [id, { link, had }] of seen.current) if (!open.some((l) => l.id === id)) {
      seen.current.delete(id);
      const side = link.asked.yours ? link.brought : link.asked, other = called(side), lapsed = Date.parse(link.until) <= nowMs();
      // Both had said yes, so their accounts may have moved before this page first read them.
      const agreed = bothAgreed(link);
      void client.fetchQuery({ ...q.accounts, staleTime: 0, retry: false }).then(({ payload }) => {
        const linked = !!payload?.items.some((a) => !had.has(a.id) && a.platform === side.platform);
        tell({ how: linked ? "linked" : agreed || payload?.complete === false ? "unknown" : lapsed ? "lapsed" : "closed", other });
      }, () => tell({ how: "unknown", other }));
    }
  }, [open, accounts]);
  return { closed, note, forget: () => setClosed(null), /** Nora said herself what became of it. */ told: (id: string, it: Closed) => { seen.current.delete(id); tell(it); } };
}

/** Where Nora knows them: their accounts, and how one more of theirs is brought together with these. */
export function Accounts() {
  const accounts = useQuery(q.accounts), links = useQuery(q.links), proofs = useQuery(q.proofs), client = useQueryClient();
  const { closed, note, forget, told } = useClosed(links.data?.payload?.items, accounts.data?.payload?.items);
  /** The request that they opened just now, which is what to read next. */
  const [opened, setOpened] = useState<string | null>(null);
  const items = accounts.data?.payload?.items ?? [];
  /** Whether there surely is none of a chat. Who brings their first is told so where they did, so that stays until they leave. */
  const none = !!accounts.data && accounts.data.payload?.complete !== false && !items.some((a) => isChat(a.platform)), [had, setHad] = useState(false), manages = useManages();
  if (none && !had) setHad(true);
  const noChat = [t("you.noAccount"), !manages && t("you.noAccountNote")].filter(Boolean).join(t("join.sentences")), open = links.data?.payload?.items ?? [];
  useEffect(() => forgetUsed(open), [links.data]);
  const forAll = FOR_ALL.find((reason) => items.some((a) => a.reason === reason));
  /** Whether the window that asks for proof could not be had. */
  const [away, setAway] = useState(false);
  const prove = async () => {
    const held = proofs.data?.payload?.items ?? [];
    const theirs = (["passkey", "second_factor"] as const).filter((kind) => held.some((p) => p.kind === kind));
    const given = await askProof({ ways: theirs.length ? theirs : ["host_code"], atHost: true });
    setAway(given === null);
    if (given) await client.invalidateQueries({ queryKey: q.accounts.queryKey });
  };
  return (
    <Pane title={t("you.accounts")}>
      {!(links.error instanceof Unserved) && <ReadNotice error={links.error} what={t("read.links")} shownAt={links.data && links.dataUpdatedAt} />}
      {open.map((l) => <Request key={l.id} link={l} next={l.id === opened} linked={(other) => told(l.id, { how: "linked", other })} />)}
      {closed && <p ref={note} tabIndex={-1} className="note" role="status">{t(`link.closed.${closed.how}`, { other: closed.other })}</p>}
      <Held read={accounts} what={t("read.accounts")} none={noChat}>{(all) => <ul className="rows">{all.items.map((a) => <li key={a.id}><OneAccount account={a} opened={(link) => { forget(); setOpened(link); }} others={all.items.filter((b) => b !== a)} /></li>)}</ul>}</Held>
      {none && !!items.length && <p className="soft nochat">{noChat}</p>}
      {had && manages && <Suspense fallback={null}><First none={none} /></Suspense>}
      {forAll && <p className="small soft">{t(`link.why.${forAll}`)}</p>}
      {forAll === "second_factor_needed" && proofs.data?.payload && <Button variant="outline" size="sm" onClick={() => void prove()}>{t("link.prove")}</Button>}
      {away && <p className="small danger" role="alert">{t("act.unreached")}</p>}
    </Pane>
  );
}

function OneAccount({ account, others, opened }: { account: Account; others: Account[]; opened: (link: string) => void }) {
  const { id, platform, label, can, reason } = account, name = platformName(platform);
  const [bringing, setBringing] = useState(false);
  /** Whether unlinking waits for a yes; false once they kept it. */
  const [asked, setAsked] = useState<boolean | null>(null);
  const { act, busy, failure } = useActHere(WHY), client = useQueryClient(), written = holdsText(unsent.use());
  const ways = useQuery(q.ways), proofs = useQuery(q.proofs);
  const unlink = async () => {
    // It ends every session of theirs, this one too, so there is nothing left to read.
    if (await act((person) => withProof(() => submit(DOOR, person, { kind: "unlink", subject: id })))) return leave();
    setAsked(false);
    await client.invalidateQueries({ queryKey: q.accounts.queryKey });
  };
  /** The platform's own sign-in, where that is what is missing. */
  const signs = reason === "account_not_proved" && providersOf(ways.data?.providers).find((p) => p === platform);
  // Without the field this Nora has no linking, and nothing is said of it.
  const why = can === null || (reason === "account_not_proved" && !ways.data && ways.error) ? t("link.unknown") : reason === "account_not_proved" ? ways.data && t(opens(platform, ways.data) ? "link.why.account_not_proved" : "link.why.noSignIn") : reason && !FOR_ALL.some((r) => r === reason) ? t(`link.why.${reason}`) : null;
  return (
    <>
      <Row mark={<Brand of={platform} />} id={`c-${id}`} name={name} line={<>{label}{!signs && <>{label && why && <br />}{why}</>}</>}>
        {signs && <Provider of={signs} go="link.signIn" next="/you?view=control" inside small about={`c-${id} c-${id}-line c-${id}-why`} />}
        {!!can?.length && <span className="ways">
          {can.includes("link") && <Button variant="outline" size="sm" aria-describedby={`c-${id} c-${id}-line`} aria-expanded={bringing} onClick={() => setBringing(!bringing)}>{t("link.begin")}</Button>}
          {can.includes("unlink") && !asked && <Button variant="outline" size="sm" aria-describedby={`c-${id} c-${id}-line`} autoFocus={asked === false} disabled={busy} onClick={() => setAsked(true)}>{t("link.unlink")}</Button>}
        </span>}
      </Row>
      {signs && <p id={`c-${id}-why`} className="small soft below">{t("link.signInWhy", { platform: name })}</p>}
      {asked && <Ask note={[t("link.unlinkNote", { platform: name }), !backIn(others, ways.data, proofs.error ? undefined : proofs.data?.payload?.items) && t("link.unlinkOut"), written && t("you.unsent")].filter(Boolean).join(t("join.sentences"))} yes={t("link.unlinkYes")} no={t("you.keep")} busy={busy} onYes={() => void unlink()} onNo={() => setAsked(false)} />}
      {failure}
      {bringing && can?.includes("link") && <Bring account={account} opened={(link) => { setBringing(false); opened(link); }} />}
    </>
  );
}

/** Draws again once a moment has passed, for nobody tells that a code lapsed. */
function useUntil(until: string | undefined) {
  const [, beat] = useReducer((n: number) => n + 1, 0);
  useEffect(() => {
    if (!until) return;
    const at = setTimeout(beat, Math.max(0, (Date.parse(until) - nowMs()) / pace()) + 100);
    return () => clearTimeout(at);
  }, [until]);
}

/** One account shows a code and the other gives it. That brings the two together, and links nothing yet. */
function Bring({ account, opened }: { account: Account; opened: (link: string) => void }) {
  const { person } = session.use(), shown = useCode(person, account.id), client = useQueryClient(), field = useId();
  const [had, setHad] = useState(!!shown);
  const [code, setCode] = useState("");
  const making = useActHere(WHY), giving = useActHere(WHY), there = useRef<HTMLParagraphElement>(null), entry = useRef<HTMLInputElement>(null);
  useUntil(shown?.until);
  const make = async () => {
    if (!(await making.act(asked))) return;
    flushSync(() => setHad(true));
    settle(there.current);
  };
  const asked = async (who: string): Promise<Act> => {
    const said = await withProof(() => submit(DOOR, who, { kind: "link_code", subject: account.id }));
    const made = told(said.payload);
    if (said.outcome !== "complete") return said;
    // Told without a code, it lapsed before the answer came.
    if (!made?.code || !made.until) return { outcome: "rejected", reason: "link_code_lapsed" };
    showCode({ person: who, account: account.id, platform: account.platform, code: made.code, until: made.until, beside: client.getQueryData(q.links.queryKey)?.payload?.items.map((l) => l.id) ?? [] });
    return said;
  };
  const give = async () => {
    let link: string | null | undefined;
    if (!(await giving.act(async (who) => {
      const said = await withProof(() => submit(DOOR, who, { kind: "link", subject: account.id, code: code.trim() }));
      link = told(said.payload)?.link;
      return said;
    }))) return;
    setCode("");
    await client.invalidateQueries({ queryKey: q.links.queryKey });
    opened(link ?? "");
  };
  return (
    <div className="adding swap">
      <p className="small">{t("link.how")}</p>
      {shown ? (
        <div role="status">
          <p ref={there} tabIndex={-1} className="mono linkcode">{shown.code}</p>
          <p className="small soft">{t("link.codeNote", { time: clock(shown.until) })}</p>
          <Button variant="ghost" size="sm" onClick={() => { flushSync(() => { forgetCode(); setHad(false); }); entry.current?.focus(); }}>{t("link.codeInstead")}</Button>
        </div>
      ) : (
        <>
          {had && <p className="small soft" role="status">{t("link.codeOver")}</p>}
          <Button variant="outline" disabled={making.busy} onClick={() => void make()}>{t(had ? "link.codeNew" : "link.codeShow")}</Button>
        </>
      )}
      {making.failure}
      {!shown && <form onSubmit={(e) => (e.preventDefault(), void give())}>
        <div className="field">
          <label htmlFor={field}>{t("link.codeField")}</label>
          <Input ref={entry} id={field} className="mono" autoComplete="off" autoCapitalize="characters" autoCorrect="off" spellCheck={false} maxLength={64} value={code} onChange={(e) => setCode(e.target.value)} required />
        </div>
        {giving.failure}
        <Button type="submit" variant="outline" disabled={giving.busy}>{t("link.codeGive")}</Button>
      </form>}
    </div>
  );
}

/** An open request, as Nora says it stands: what will be so once both said yes, before anybody does. Nobody chooses who stays. */
function Request({ link, next, linked }: { link: Link; next: boolean; linked: (other: string) => void }) {
  const { id, revision, asked, brought, effect } = link, client = useQueryClient(), written = holdsText(unsent.use());
  const mine = asked.yours ? asked : brought, other = asked.yours ? brought : asked;
  const stay = (effect.survivor === "asked") === asked.yours;
  const { act, busy, failure } = useActHere(WHY), title = useRef<HTMLHeadingElement>(null);
  useEffect(() => { if (next) title.current?.focus(); }, [next]);
  const finishing = bothAgreed(link);
  const decide = async (kind: "approve_link" | "refuse_link") => {
    let state: string | null | undefined;
    await act(async (person) => {
      const said = await withProof(() => submit(DOOR, person, { kind, subject: id, revision }));
      state = told(said.payload)?.state;
      // Their yes is written down, and Nora goes on by herself.
      return kind === "approve_link" && said.outcome === "incomplete" ? { outcome: "incomplete", reason: "carried_on" } : said;
    });
    // Where theirs is the one that ends, so did this session.
    if (state === "linked" && !stay) return leave();
    if (state === "linked") {
      // It is open no more, so it goes before the lists are read again: the accounts may well come first.
      client.setQueryData(q.links.queryKey, (had) => had?.payload ? { ...had, payload: { ...had.payload, items: had.payload.items.filter((l) => l.id !== id) } } : had);
      linked(called(other));
      return client.invalidateQueries();
    }
    await client.invalidateQueries({ queryKey: q.links.queryKey });
    // What they pressed goes once they agreed, though the request stays.
    setTimeout(() => settle(title.current));
  };
  return (
    <section className="request" aria-labelledby={`l-${id}`}>
      <h3 ref={title} id={`l-${id}`} tabIndex={-1}><Link2 className="i" aria-hidden="true" />{t("link.title", { mine: called(mine), other: called(other) })}</h3>
      <ul className="small">
        <li>{t(stay ? "link.youStay" : "link.otherStays", { other: called(other) })}</li>
        {effect.joins_access && <li>{t("link.access")}</li>}
        {effect.joins_private_conversation && <li>{t("link.talk")}</li>}
        {effect.ends_other_sign_ins && <li>{t(stay ? "link.theirsEnd" : "link.yoursEnd")}</li>}
        {!stay && written && <li>{t("you.unsent")}</li>}
        <li>{t("link.forGood")}</li>
      </ul>
      <p className="small soft" role="status">{t(finishing ? "link.finishing" : mine.approved ? "link.waits" : other.approved ? "link.theyDid" : "link.bothNeeded", { time: clock(link.until) })}</p>
      {!finishing && !mine.approved && <p className="small"><b>{t("link.onlyYours")}</b></p>}
      {failure}
      {!finishing && (
        <div className="ways">
          {!mine.approved && <Button disabled={busy} onClick={() => void decide("approve_link")}>{t("link.approve")}</Button>}
          <Button variant="outline" disabled={busy} onClick={() => void decide("refuse_link")}>{t(mine.approved ? "link.takeBack" : "link.refuse")}</Button>
        </div>
      )}
    </section>
  );
}
