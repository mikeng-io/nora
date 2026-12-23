import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link2 } from "lucide-react";
import { useEffect, useId, useReducer, useRef, useState } from "react";
import { Unserved, type Schemas } from "../api/client";
import { q } from "../api/queries";
import { submit } from "../api/submit";
import { holdsText, unsent } from "../conversation/unsent";
import { Brand } from "../gate/Brand";
import { Provider, providersOf } from "../gate/Provider";
import { t, type MessageKey } from "../i18n";
import { nowMs, pace } from "../now";
import { Pane, Row } from "../shell/panes";
import { platformName } from "../shell/people";
import { askProof, withProof } from "../shell/proof";
import { session } from "../shell/session";
import { Held, ReadNotice } from "../threads/ReadNotice";
import { clock } from "../time";
import { useActHere } from "./keyboard";
import { forgetCode, showCode, useCode } from "./linkcode";
import { Ask, leave } from "./parts";

type Account = Schemas["AccountItem"];
type Link = Schemas["LinkItem"];
const DOOR = "/v1/management/operations";

const WHY: Partial<Record<string, MessageKey>> = {
  no_such_code: "link.noCode", own_code: "link.ownCode", account_brought_in: "link.broughtIn", no_such_link: "link.gone", link_lapsed: "link.gone", stale_revision: "link.changed", carried_on: "link.carriedOn",
  account_not_proved: "link.why.account_not_proved", second_factor_needed: "link.why.second_factor_needed", linking_not_set_up: "link.why.linking_not_set_up", account_not_linkable: "link.why.account_not_linkable", link_code_lapsed: "link.codeOver",
};
/** These hold for every account of theirs alike, so they are said once. */
const FOR_ALL = ["linking_not_set_up", "second_factor_needed"] as const;

const called = ({ platform, label }: { platform: string; label?: string | null }) => [platformName(platform), label].filter(Boolean).join(" ");

/** Where Nora knows them: their accounts, and how one more of theirs is brought together with these. */
export function Accounts() {
  const accounts = useQuery(q.accounts), links = useQuery(q.links), proofs = useQuery(q.proofs), client = useQueryClient();
  const [linked, setLinked] = useState(false);
  /** The request that they opened just now, which is what to read next. */
  const [opened, setOpened] = useState<string | null>(null);
  const items = accounts.data?.payload?.items ?? [], open = links.data?.payload?.items ?? [];
  // A code is good for once, and this one was brought.
  const used = open.some((l) => l.asked.yours);
  useEffect(() => { if (used) forgetCode(); }, [used]);
  const forAll = FOR_ALL.find((reason) => items.some((a) => a.reason === reason));
  const prove = async () => {
    const held = proofs.data?.payload?.items ?? [];
    if (await askProof({ ways: (["passkey", "second_factor"] as const).filter((kind) => held.some((p) => p.kind === kind)), atHost: true })) await client.invalidateQueries({ queryKey: q.accounts.queryKey });
  };
  return (
    <Pane title={t("you.accounts")}>
      {!(links.error instanceof Unserved) && <ReadNotice error={links.error} what={t("read.links")} shownAt={links.data && links.dataUpdatedAt} />}
      {open.map((l) => <Request key={l.id} link={l} next={l.id === opened} linked={() => setLinked(true)} />)}
      {linked && <p className="note" role="status">{t("link.done")}</p>}
      <Held read={accounts} what={t("read.accounts")}>{(all) => <ul className="rows">{all.items.map((a) => <li key={a.id}><OneAccount account={a} opened={setOpened} only={all.complete && all.items.length === 1} /></li>)}</ul>}</Held>
      {forAll && <p className="small soft">{t(`link.why.${forAll}`)}</p>}
      {forAll === "second_factor_needed" && proofs.data && <button className="b sm" onClick={() => void prove()}>{t("link.prove")}</button>}
    </Pane>
  );
}

function OneAccount({ account, only, opened }: { account: Account; only: boolean; opened: (link: string) => void }) {
  const { id, platform, label, can, reason } = account, name = platformName(platform);
  const [bringing, setBringing] = useState(false);
  /** Whether unlinking waits for a yes; false once they kept it. */
  const [asked, setAsked] = useState<boolean | null>(null);
  const { act, busy, failure } = useActHere(WHY), client = useQueryClient(), written = holdsText(unsent.use());
  const unlink = async () => {
    // It ends every session of theirs, this one too, so there is nothing left to read.
    if (await act((person) => withProof(() => submit(DOOR, person, { kind: "unlink", subject: id })))) return leave();
    setAsked(false);
    await client.invalidateQueries({ queryKey: q.accounts.queryKey });
  };
  const door = providersOf(useQuery(q.ways).data?.providers).find((p) => p === platform);
  // Without the field this Nora has no linking, and nothing is said of it.
  const why = can === null ? t("link.unknown") : reason && !FOR_ALL.some((r) => r === reason) ? t(`link.why.${reason}`) : null;
  return (
    <>
      <Row mark={<Brand of={platform} />} id={`c-${id}`} name={name} line={<>{label}{label && why && <br />}{why}</>}>
        {reason === "account_not_proved" && door && <Provider of={door} go="link.signIn" next="/you?view=control" inside small about={`c-${id} c-${id}-line`} />}
        {!!can?.length && <span className="ways">
          {can.includes("link") && <button className="b sm" aria-describedby={`c-${id} c-${id}-line`} aria-expanded={bringing} onClick={() => setBringing(!bringing)}>{t("link.begin")}</button>}
          {can.includes("unlink") && !asked && <button className="b sm" aria-describedby={`c-${id} c-${id}-line`} autoFocus={asked === false} disabled={busy} onClick={() => setAsked(true)}>{t("link.unlink")}</button>}
        </span>}
      </Row>
      {asked && <Ask note={[t("link.unlinkNote", { platform: name }), only && t("link.unlinkOnly"), written && t("you.unsent")].filter(Boolean).join(t("join.sentences"))} yes={t("link.unlinkYes")} no={t("you.keep")} busy={busy} onYes={() => void unlink()} onNo={() => setAsked(false)} />}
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
  const making = useActHere(WHY), giving = useActHere(WHY);
  useUntil(shown?.until);
  const make = () => making.act(async (who) => {
    const said = await withProof(() => submit(DOOR, who, { kind: "link_code", subject: account.id }));
    const made = said.payload;
    if (said.outcome !== "complete") return said;
    // Told without a code, it lapsed before the answer came.
    if (!made?.code || !made.until) return { outcome: "rejected", reason: "link_code_lapsed" };
    showCode({ person: who, account: account.id, code: made.code, until: made.until });
    setHad(true);
    return said;
  });
  const give = async () => {
    let link: string | null | undefined;
    if (!(await giving.act(async (who) => {
      const said = await withProof(() => submit(DOOR, who, { kind: "link", subject: account.id, code: code.trim() }));
      link = said.payload?.link;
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
          <p className="mono linkcode">{shown.code}</p>
          <p className="small soft">{t("link.codeNote", { time: clock(shown.until) })}</p>
          <button className="b q sm" onClick={() => { forgetCode(); setHad(false); }}>{t("link.codeInstead")}</button>
        </div>
      ) : (
        <>
          {had && <p className="small soft" role="status">{t("link.codeOver")}</p>}
          <button className="b" disabled={making.busy} onClick={() => void make()}>{t(had ? "link.codeNew" : "link.codeShow")}</button>
        </>
      )}
      {making.failure}
      {!shown && <form onSubmit={(e) => (e.preventDefault(), void give())}>
        <div className="field">
          <label htmlFor={field}>{t("link.codeField")}</label>
          <input id={field} className="input mono" autoComplete="off" autoCapitalize="characters" autoCorrect="off" spellCheck={false} maxLength={64} value={code} onChange={(e) => setCode(e.target.value)} required />
        </div>
        {giving.failure}
        <button className="b" disabled={giving.busy}>{t("link.codeGive")}</button>
      </form>}
    </div>
  );
}

/** An open request, as Nora says it stands: what will be so once both said yes, before anybody does. Nobody chooses who stays. */
function Request({ link, next, linked }: { link: Link; next: boolean; linked: () => void }) {
  const { id, revision, asked, brought, effect } = link, client = useQueryClient(), written = holdsText(unsent.use());
  const mine = asked.yours ? asked : brought, other = asked.yours ? brought : asked;
  const stay = (effect.survivor === "asked") === asked.yours;
  const { act, busy, failure } = useActHere(WHY), title = useRef<HTMLHeadingElement>(null);
  useEffect(() => { if (next) title.current?.focus(); }, [next]);
  const finishing = link.state === "finishing" || (asked.approved && brought.approved);
  const decide = async (kind: "approve_link" | "refuse_link") => {
    let state: string | null | undefined;
    await act(async (person) => {
      const said = await withProof(() => submit(DOOR, person, { kind, subject: id, revision }));
      state = said.payload?.state;
      // Their yes is written down, and Nora goes on by herself.
      return kind === "approve_link" && said.outcome === "incomplete" ? { outcome: "incomplete", reason: "carried_on" } : said;
    });
    // Where theirs is the one that ends, so did this session.
    if (state === "linked" && !stay) return leave();
    if (state === "linked") {
      linked();
      return client.invalidateQueries();
    }
    await client.invalidateQueries({ queryKey: q.links.queryKey });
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
      {failure}
      {!finishing && (
        <div className="ways">
          {!mine.approved && <button className="b pri" disabled={busy} onClick={() => void decide("approve_link")}>{t("link.approve")}</button>}
          <button className="b" disabled={busy} onClick={() => void decide("refuse_link")}>{t(mine.approved ? "link.takeBack" : "link.refuse")}</button>
        </div>
      )}
    </section>
  );
}
