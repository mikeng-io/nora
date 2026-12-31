// Answers the client's requests from the sample, as the door would, for routes that exist.
import type { Schemas } from "../client";
import type { Changed, Split } from "../panel";
import { answered, demo } from "../demo";
import * as circle from "./circle";
import { nothing, ok, page, people } from "./common";
import { sampleDay } from "./days";
import { sampleStatistics } from "./statistics";
import { approve, draftItem, draftList } from "./drafts";
import { attachmentItem, attachmentList, fileItem, files, takeFile } from "./files";
import { healthList, interruptionList } from "./health";
import { skillList, toolList } from "./herself";
import { askRelink, lookRelink } from "./relink";
import { lookConnecting } from "./connections";
import { lookOperation, ofPanel, operate } from "./operate";
import { access, changeList, holderList, peopleList, resourceList, setupList, statementList } from "./manage";
import * as merged from "./merged";
import { sampleMusic } from "./music";
import { offerItem, pickOffer } from "./offers";
import { markList, mediaItem, mediaList, referenceList, sayOfFace } from "./photos";
import { sampleLines, sampleSay } from "./proposed";
import { announce, sampleState } from "./state";
import { sampleComing, sampleThreads } from "./threads";
import { samplePlaces } from "./days";
import type { components } from "../contract.gen";
import { nowMs } from "../../now";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

/** One page of a list, or that the place to go on from is gone. */
const paged = (answer: unknown) => (answer ? json(answer) : json({ error: "invalid_cursor" }, 400));

/** What Nora holds is much, so it is told only when somebody asks for it. */
const told = async () => { await new Promise((go) => setTimeout(go, 60)); return import("./graph"); };

/** What the first release had no route for. */
const unserved = () => json({ error: "not_found" }, 404);
const may = (by: string): boolean => (by === "changes" ? tells("setting") || tells("connected") : resourceList().payload?.items.some((p) => (by === "any" ? p.kind === "instance" && p.actions.length > 0 : (p.actions as string[]).includes(by))) ?? false);
/** Whether a change is told to them: one of a connection to whoever may manage credentials, and any other to whoever may manage settings. */
const OF_CONNECTIONS: Changed["change"][] = ["credential_given", "credential_replaced", "connected", "paused", "resumed", "disconnected"], tells = (change: Changed["change"]) => may(OF_CONNECTIONS.includes(change) ? "manage_credentials" : "manage_settings");
/** One thing of what she did or how she was set, by the same right as the list of them. */
async function one(give: () => Promise<object | null>, by = "manage_settings") { const got = may(by) ? await give() : null; return json(got ? ok(got) : nothing()); }
/** What she is set to and what she did is for whoever may manage settings, what she is connected to for whoever may manage credentials, and the steps of her set-up for whoever manages anything of the whole of her. Anybody else is answered as if there were none, and so is everybody by a Nora who holds nothing of it. */
async function hers<T>(give: () => Promise<T | null>, order: string, by: "manage_settings" | "manage_credentials" | "any" | "changes" = "manage_settings") {
  if (!may(by)) return json(nothing());
  const got = await give();
  return json(got ? ok({ order, complete: true, next_cursor: null, ...(Array.isArray(got) ? { items: got } : got) }) : nothing());
}
/** By what a list is to be narrowed, from its address. */
const narrowedBy = (url: URL) => Object.fromEntries(["unit", "kind", "outcome", "date"].flatMap((key) => { const value = url.searchParams.get(key); return value ? [[key, value]] : []; }));

/** What a thing somebody asks about is called now, as Nora reads it back. */
async function named({ kind, id }: components["schemas"]["About"]): Promise<string | null> {
  switch (kind) {
    case "thread": return sampleThreads().find((th) => th.id === id)?.text ?? null;
    case "person": return Object.values(people).find((p) => p.id === id)?.name ?? null;
    case "place": return samplePlaces().find((p) => p.id === id)?.name ?? null;
    case "document": return merged.documentItem(id)?.payload?.title ?? null;
    case "row": return (await told()).holding(id)?.text ?? null;
  }
}

/** What became of an act on a matter: a stop, a yes to a draft or a pick. */
function operated(kind: "stop" | "approval" | "pick", { id, subject, unit, option }: { id: string; subject: string; unit?: string; option?: string }) {
  const end = <P extends { reason?: string | null }>(did: P) => {
    const outcome = did.reason ? "rejected" as const : "complete" as const;
    return { ...ok({ id, kind, subject, ...did, outcome, recorded_at: new Date().toISOString() }), outcome };
  };
  if (kind === "approval") return end(approve(subject));
  if (kind === "pick") return end({ option, reason: pickOffer(subject, option!) });
  const thread = sampleThreads().find((th) => th.id === subject);
  const reason = !thread ? "no_such_thread" : thread.state !== "open" ? "already_ended" : !thread.stoppable ? "owed_to_no_one_person" : null;
  if (!reason) { sampleState.stopped.add(subject); announce("threads"); }
  return end({ unit, reason });
}

/** She wants fresh proof first, with what this person has set up, or with a code where that is nothing. Who may do what is changed with nothing weaker (`strong`). */
function unproven(strong = false): Response {
  const kinds = [...new Set(sampleState.proofs.map((p) => p.kind))];
  return json({ error: "fresh_proof_required", ...(strong && !kinds.length ? { step: "second_factor", steps: ["host_code"], reason: "set_up_at_host" } : kinds.length ? { step: "second_factor", steps: kinds } : { step: "sign_in", steps: ["code"] }) }, 403);
}

const CODE = "246810";
type S = components["schemas"];
type Managed = S["management_operations.add_proof"] | S["management_operations.approve_link"] | S["management_operations.end_session"] | S["management_operations.link"] | S["management_operations.link_code"] | S["management_operations.refuse_link"]
  | S["management_operations.remove_proof"] | S["management_operations.unlink"] | S["management_operations.turn_off_recognition"] | S["management_operations.turn_on_recognition"] | S["management_operations.acknowledge_recognition"] | S["management_operations.turn_off_social_reading"] | S["management_operations.turn_on_social_reading"];

function manage(op: Managed): Response {
  if (!["end_session", "turn_off_recognition", "acknowledge_recognition", "turn_off_social_reading"].includes(op.kind) && !sampleState.signedInAgain) return unproven();
  const ended = (more: Partial<S["ManagementOperationItem"]> = {}) => {
    const outcome = more.reason ? "rejected" as const : "complete" as const;
    announce("you");
    return json({ ...ok({ id: op.id, kind: op.kind, subject: "subject" in op ? op.subject : null, outcome, reason: null, ...more }), outcome });
  };
  switch (op.kind) {
    case "turn_on_recognition": case "turn_off_recognition":
      sampleState.recognition = { state: op.kind === "turn_on_recognition" ? "on" : "off", since: new Date().toISOString() };
      return ended();
    case "acknowledge_recognition":
      sampleState.recognition = { ...sampleState.recognition, told: true };
      return ended();
    case "turn_on_social_reading": case "turn_off_social_reading":
      sampleState.socialReading = op.kind === "turn_on_social_reading";
      return ended();
    case "end_session":
      sampleState.endedSessions.add(op.subject);
      if (op.subject === "session-here") demo.signedIn.set(false);
      return ended();
    case "link_code": return ended({ code: "7K2M-9QXD-4TBH", until: new Date(nowMs() + 3 * 3_600_000).toISOString() });
    case "link":
      sampleState.link = { id: "link-sample", from: "brought", approved: false, opened: nowMs() };
      return ended({ link: "link-sample" });
    case "approve_link":
      if (!sampleState.link) return ended({ reason: "no_such_link" });
      sampleState.link = { ...sampleState.link, approved: true };
      return ended({ state: "waiting" });
    case "refuse_link":
      sampleState.link = null;
      return ended();
    case "unlink":
      sampleState.unlinked.add(op.subject);
      demo.signedIn.set(false);
      return ended();
    case "add_proof":
      if (op.code && op.code !== CODE) return ended({ reason: "proof_refused" });
      sampleState.proofs = [...sampleState.proofs, { id: `${op.code ? "totp" : "passkey"}:${op.id.slice(-12)}`, kind: op.code ? "second_factor" : "passkey", label: op.label ?? null, daysAgo: 0 }];
      return ended();
    case "remove_proof":
      sampleState.proofs = sampleState.proofs.filter((p) => p.id !== op.subject);
      return ended();
  }
}

/** WebAuthn's own JSON, for the host the page is at, so that a real device could answer it too. */
const CHALLENGE = "c2FtcGxlLWNoYWxsZW5nZS1vZi1ub3Rob3VnaHQ";
const asks = () => ({ challenge: CHALLENGE, rpId: location.hostname, userVerification: "required", timeout: 60_000 });
const makes = () => ({
  challenge: CHALLENGE, rp: { id: location.hostname, name: "Nora" }, user: { id: "cGVyc29uLXlvdQ", name: people.you.name, displayName: people.you.name },
  pubKeyCredParams: [{ type: "public-key", alg: -7 }, { type: "public-key", alg: -257 }], excludeCredentials: [], timeout: 60_000,
  authenticatorSelection: { residentKey: "required", requireResidentKey: true, userVerification: "required" }, attestation: "none",
});
/** A picture of squares, which no app reads: what it stands for is invented. */
const SQUARES = `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 25 25"><path fill="#fff" d="M0 0h25v25H0z"/><path d="${Array.from({ length: 625 }, (_, i) => ((i * 7919 + (i % 25) * 104_729) % 11 < 5 ? `M${i % 25} ${Math.floor(i / 25)}h1v1h-1z` : "")).join("")}"/></svg>`)}`;

type Handler = (match: RegExpExecArray, request: Request, url: URL) => Promise<Response> | Response;

/** What the issuer asks through the browser, which the contract holds no path for. */
const handOffs: [string, RegExp, Handler][] = [
  // A terminal waits, or an outside model where the address says so.
  ["POST", /^\/v1\/sign-in\/issuer\/code$/, () => json({ redirect_to: `${location.origin}/sign-in/issuer/consent?consent_challenge=sample` })],
  ["POST", /^\/v1\/sign-in\/issuer\/consent$/, async (_m, r) => json(((await r.json()) as { challenge: string }).challenge === "model"
    ? { client: { id: "sample-model", name: "Trail notes" }, client_class: "mcp", return_host: "notes.example", kinds: ["intake.message"], scopes: [] }
    : { client: { id: "sample-line", name: "nora command line" }, client_class: "command_line", return_host: null, kinds: null, scopes: [] })],
  ["POST", /^\/v1\/sign-in\/issuer\/decision$/, async (_m, r) => ((await r.json()) as { approve: boolean }).approve && !sampleState.signedInAgain ? unproven() : json({ redirect_to: `${location.origin}/sign-in/issuer/approved` })],
];
/** What the sample answers, by the paths of the contract. */
export const routes: [string, RegExp, Handler][] = [
  ["GET", /^\/v1\/management\/rooms$/, (_m, _r, url) => json(circle.roomList(url.searchParams.get("person")))],
  ["GET", /^\/v1\/management\/rooms\/([^/]+)\/members$/, (m) => json(circle.roomMembers(decodeURIComponent(m[1]!)) ?? nothing())],
  ["GET", /^\/v1\/management\/rooms\/([^/]+)$/, (m) => json(merged.roomItem(m[1]!) ?? nothing())],
  ["GET", /^\/v1\/management\/identities$/, (_m, _r, url) => json(circle.identities(Number(url.searchParams.get("limit") ?? 25)))],
  ["GET", /^\/v1\/management\/identities\/([^/]+)$/, (m) => json(circle.identityItem(decodeURIComponent(m[1]!)) ?? nothing())],
  ["GET", /^\/v1\/management\/accounts$/, () => json(merged.accounts())],
  ["GET", /^\/v1\/management\/sessions$/, () => json(merged.sessions())],
  ["GET", /^\/v1\/management\/client-sign-ins$/, () => json(merged.clientSignIns())],
  ["GET", /^\/v1\/management\/proofs$/, () => json(merged.proofs())],
  ["GET", /^\/v1\/management\/links$/, () => json(merged.links())],
  ["GET", /^\/v1\/management\/notified-devices$/, () => json(merged.notifiedDevices())],
  ["GET", /^\/v1\/management\/resources$/, () => json(resourceList())],
  ["GET", /^\/v1\/management\/statements$/, (_m, _r, url) => json(statementList(url.searchParams.get("resource")!))],
  ["GET", /^\/v1\/management\/subjects$/, (_m, _r, url) => paged(holderList(url.searchParams.get("within")!, { action: url.searchParams.getAll("action"), cursor: url.searchParams.get("cursor"), limit: Number(url.searchParams.get("limit")) }))],
  ["POST", /^\/v1\/management\/queries$/, async (_m, r) => {
    const { collection, within, words, cursor, limit } = (await r.json()) as { collection: "subjects" | "people"; within: string; words: string; cursor: string | null; limit: number };
    return paged((collection === "people" ? peopleList : holderList)(within, { named: words, cursor, limit }));
  }],
  // The sample's days are made on this device's own clock, so that is the one it names.
  ["GET", /^\/v1\/system\/installations$/, () => json(ok(page([{ id: "installation", timezone: new Intl.DateTimeFormat().resolvedOptions().timeZone, map_seconds: 30 * 86_400, notification_key: "sample", uploads: { size: 100 * 1024 * 1024, count: 10, media_types: null, voice_seconds: null }, apps: [{ name: "Lantern Hall", url: `${location.origin}/` }], features: sampleState.gallery.on ? ["gallery"] : [] }], "id")))],
  ["GET", /^\/v1\/management\/people$/, (_m, _r, url) => paged(peopleList(url.searchParams.get("within")!, { cursor: url.searchParams.get("cursor"), limit: Number(url.searchParams.get("limit")) }))],
  ["GET", /^\/v1\/management\/changes$/, (_m, _r, url) => paged(changeList(url.searchParams.get("within")!, { person: url.searchParams.get("person")!, cursor: url.searchParams.get("cursor"), limit: Number(url.searchParams.get("limit")) }))],
  ["GET", /^\/v1\/management\/settings$/, () => hers(async () => (await import("./panel")).settings(), "declared")],
  ["GET", /^\/v1\/management\/connections$/, () => (demo.first.get() ? unserved() : hers(async () => (await import("./panel")).connections(), "declared", "manage_credentials"))],
  ["GET", /^\/v1\/management\/set-up-steps$/, () => (demo.first.get() ? unserved() : hers(async () => (await import("./panel")).steps(), "set-up", "any"))],
  ["GET", /^\/v1\/management\/instances$/, () => (demo.first.get() ? unserved() : hers(async () => (await import("./panel")).instances(), "id", "any"))],
  ["GET", /^\/v1\/management\/doctrine-layers$/, () => hers(async () => (await import("./panel")).layers(), "authority")],
  ["GET", /^\/v1\/management\/configuration-changes$/, (_m, _r, url) => hers(async () => (await import("./panel")).changed(url.searchParams.get("cursor"), tells), "at desc", "changes")],
  ["GET", /^\/v1\/management\/configuration-changes\/([^/]+)$/, (m) => (demo.first.get() ? unserved() : one(async () => (await import("./panel")).change(decodeURIComponent(m[1]!), tells), "changes"))],
  ["GET", /^\/v1\/management\/prices$/, () => (demo.first.get() ? unserved() : hers(async () => (await import("./panel")).prices(), "id"))],
  ["GET", /^\/v1\/management\/passes\/([^/]+)$/, (m) => (demo.first.get() ? unserved() : one(async () => (await import("./panel")).pass(decodeURIComponent(m[1]!))))],
  ["GET", /^\/v1\/management\/passes$/, (_m, _r, url) => hers(async () => (await import("./panel")).passes(narrowedBy(url), url.searchParams.get("cursor")), "began_at desc")],
  ["GET", /^\/v1\/management\/pass-counts$/, (_m, _r, url) => hers(async () => [(await import("./panel")).counts(Number(url.searchParams.get("days") ?? 14) as 14 | 30)], "id")],
  ["GET", /^\/v1\/management\/usage$/, (_m, _r, url) => hers(async () => (await import("./panel")).usage(url.searchParams.get("month") ?? (Number(url.searchParams.get("days")) as 14 | 30), url.searchParams.get("grouping") as Split), "value")],
  ["GET", /^\/v1\/system\/setups$/, () => json(setupList())],
  ["GET", /^\/v1\/system\/health$/, () => json(healthList())],
  ["GET", /^\/v1\/system\/health\/([^/]+)\/interruptions$/, (m) => json(interruptionList(decodeURIComponent(m[1]!)))],
  ["GET", /^\/v1\/voice\/call-offers$/, () => json(ok(page([{ id: "call", provider: "Google", knows_faces: true, quiet_seconds: 30, longest_seconds: 600 }] satisfies Schemas["CallOfferItem"][], "id")))],
  ["GET", /^\/v1\/system\/tools$/, () => json(toolList())],
  ["GET", /^\/v1\/system\/skills$/, (_m, _r, url) => json(skillList(url.searchParams.get("unit")))],
  ["GET", /^\/v1\/graph\/claims$/, () => json(merged.claims())],
  ["GET", /^\/v1\/graph\/holdings$/, async (_m, _r, url) => {
    const { holdings, holdingWords } = await told(), asked = url.searchParams, unit = asked.get("unit")!, ids = asked.get("ids");
    const [since, until] = [asked.get("since"), asked.get("until")];
    const found = ids ? holdingWords(unit, ids.split(",")) : holdings({ unit, cursor: asked.get("cursor"), limit: Number(asked.get("limit") ?? 25), ...(since ? { since, ...(until && { until }) } : { open: true }) });
    return json(found.items.length ? ok(found) : nothing());
  }],
  ["GET", /^\/v1\/graph\/holdings\/([^/]+)$/, async (m) => {
    const found = (await told()).holding(decodeURIComponent(m[1]!));
    return json(found ? ok(found) : nothing());
  }],
  ["GET", /^\/v1\/presence\/places$/, () => json(circle.places())],
  ["GET", /^\/v1\/presence\/positions$/, () => json(merged.positions())],
  ["GET", /^\/v1\/presence\/(stays|trips|times-together)$/, (m, _r, url) => {
    const day = sampleDay(m[1] as Parameters<typeof sampleDay>[0], url.searchParams.get("date"));
    return day ? json(ok({ ...page(day.items, "since desc,id"), complete: day.complete })) : json({ ...nothing(), outcome: "unavailable" }, 503);
  }],
  ["GET", /^\/v1\/presence\/statistics$/, (_m, _r, url) => {
    const asked = (name: string) => url.searchParams.get(name)!, found = sampleStatistics(asked("person"), asked("since"), asked("until"));
    return json(ok({ ...page(found ? [found.read] : [], "person"), complete: found?.complete !== false }));
  }],
  ["GET", /^\/v1\/files\/documents$/, (_m, _r, url) => json(merged.documents(url.searchParams.get("state") ?? "active", undefined, url.searchParams.get("room")))],
  ["GET", /^\/v1\/files\/documents\/([^/]+)$/, (m) => json(merged.documentItem(m[1]!) ?? nothing())],
  ["GET", /^\/v1\/files\/documents\/([^/]+)\/revisions$/, (m) => json(merged.revisions(m[1]!))],
  ["GET", /^\/v1\/files\/documents\/([^/]+)\/revisions\/([^/]+)$/, (m) => json(merged.revision(m[1]!, Number(m[2])) ?? nothing())],
  ["GET", /^\/v1\/files\/media$/, (_m, _r, url) => { const asked = Object.fromEntries(url.searchParams) as { unit: string }; return json(mediaList({ ...asked, limit: Number(url.searchParams.get("limit") ?? 25) })); }],
  ["GET", /^\/v1\/files\/media\/([^/]+)\/marks$/, (m) => json(markList(decodeURIComponent(m[1]!)))],
  ["GET", /^\/v1\/files\/references$/, () => json(referenceList())],
  ["GET", /^\/v1\/files\/media\/([^/]+)$/, (m) => json(mediaItem(decodeURIComponent(m[1]!)))],
  ["POST", /^\/v1\/files\/queries$/, async (_m, r) => {
    const body = (await r.json()) as Schemas["documents.query"] | Schemas["media.query"];
    if (body.collection === "media" && (body.words.length > 200 || !/^\s*\S+(\s+\S+){0,11}\s*$/.test(body.words))) return json({ error: "invalid_request" }, 400);
    return json(body.collection === "media" ? mediaList(body) : merged.documentSearch(body.words, body.state ?? "active", body.room));
  }],
  ["POST", /^\/v1\/files\/operations$/, async (_m, r) => json(merged.changeDocument((await r.json()) as Parameters<typeof merged.changeDocument>[0]))],
  ["GET", /^\/v1\/files\/exports$/, (_m, _r, url) => json(files(url.searchParams.get("room")))],
  ["GET", /^\/v1\/files\/exports\/([^/]+)$/, (m) => json(fileItem(decodeURIComponent(m[1]!)) ?? nothing())],
  ["GET", /^\/v1\/files\/attachments$/, (_m, _r, url) => paged(attachmentList({ unit: url.searchParams.get("unit")!, room: url.searchParams.get("room"), cursor: url.searchParams.get("cursor"), limit: Number(url.searchParams.get("limit") ?? 25) }))],
  ["GET", /^\/v1\/files\/attachments\/([^/]+)$/, (m) => json(attachmentItem(decodeURIComponent(m[1]!)))],
  ["PUT", /^\/v1\/files\/blobs\/([^/]+)$/, async (m, r) => json(takeFile(m[1]!, await r.arrayBuffer()))],
  ["POST", /^\/v1\/management\/operations$/, async (_m, r) => {
    const op = (await r.json()) as Managed | S["management_operations.grant"] | S["management_operations.retract"] | S["relink_operations.relink"] | S["feature_operations.turn_on_feature"] | S["feature_operations.turn_off_feature"] | Parameters<typeof circle.wear>[0] | Parameters<typeof merged.changeDevice>[0];
    if (ofPanel(op)) return sampleState.signedInAgain ? json(await operate(op)) : unproven(true);
    if (op.kind === "profile") return json(circle.wear(op));
    if (op.kind === "add_notified_device" && !sampleState.signedInAgain) return unproven();
    if (op.kind === "add_notified_device" || op.kind === "renew_notified_device" || op.kind === "remove_notified_device") return json(merged.changeDevice(op));
    if (op.kind === "relink") return sampleState.signedInAgain ? json(askRelink(op)) : unproven();
    if (op.kind === "turn_on_feature" || op.kind === "turn_off_feature") {
      if (!sampleState.signedInAgain) return unproven();
      const recorded_at = new Date().toISOString();
      sampleState.gallery = { on: op.kind === "turn_on_feature", by: "you", since: recorded_at };
      announce("manage");
      return json({ ...ok({ id: op.id, kind: op.kind, subject: op.subject, outcome: "complete", reason: null, recorded_at }), outcome: "complete" });
    }
    if (op.kind !== "grant" && op.kind !== "retract") return manage(op);
    const said = await access.change(op);
    if (said === "unproven") return unproven(true);
    return json({ ...ok({ id: op.id, kind: op.kind, subject: op.subject, recorded_at: new Date().toISOString(), ...said }), outcome: said.outcome }, said.outcome === "unavailable" || said.outcome === "uncertain" ? 503 : 200);
  }],
  ["GET", /^\/v1\/management\/operations\/([^/]+)$/, async (m) => { const under = await lookConnecting(m[1]!); return json(under ? ok(under) : ((await lookOperation(m[1]!)) ?? (await lookRelink(m[1]!)) ?? nothing())); }],
  ["GET", /^\/v1\/graph\/messages$/, (_m, _r, url) => json(ok(sampleLines(url.searchParams.get("cursor"))))],
  ["POST", /^\/v1\/intake\/operations$/, async (_m, r) => {
    const all = (await r.json()) as S["own_face_operations.name_own_face"] | S["own_face_operations.refuse_name"] | S["own_face_operations.remove_reference"] | S["message_operations.message"] | { id: string; kind: "dispute" | "forget" | "stop"; unit: string; subject: string } | { id: string; kind: "approval" | "pick"; subject: string; option: string };
    if (all.kind === "name_own_face" || all.kind === "refuse_name" || all.kind === "remove_reference") {
      const came = sayOfFace(all);
      return json({ ...ok({ ...all, ...came, recorded_at: new Date().toISOString() }), outcome: came.outcome });
    }
    const { kind, ...said } = all;
    if (/_place$/.test(kind)) return json(circle.onPlace({ kind, ...said } as unknown as Parameters<typeof circle.onPlace>[0]));
    if ("subject" in said && !("unit" in said && kind !== "stop")) return json(operated(kind as "stop" | "approval" | "pick", said));
    if ("subject" in said) {
      if (kind === "forget" && !sampleState.signedInAgain) return unproven();
      const { id, unit, subject } = said;
      const known = merged.held().some((c) => c.id === subject) && !(kind === "dispute" && sampleState.hidden.has(subject));
      const done = sampleState.intake.get(id) ?? { outcome: known ? "complete" as const : "rejected" as const, reason: known ? null : "no_such_claim" as const };
      sampleState.intake.set(id, done);
      if (done.outcome === "complete") { sampleState.hidden.add(subject); announce("you"); }
      return json({ ...ok({ id, kind, unit, subject, ...done, recorded_at: new Date().toISOString() }), outcome: done.outcome });
    }
    const { about } = said;
    const taken = sampleSay({ ...said, about: about && { ...about, name: await named(about) } });
    if (!taken) return json({ ...ok(null), outcome: "rejected" });
    const { line, at } = taken;
    return json({ ...ok({ id: said.id, kind, subject: line, outcome: "complete", recorded_at: at }), outcome: "complete" });
  }],
  ["GET", /^\/v1\/contract$/, async () => json((await import("../../../contract/v1.json")).default)],
  ["GET", /^\/v1\/music\/lists$/, (_m, _r, url) => json(sampleMusic.lists(url.searchParams.get("unit")!))],
  ["GET", /^\/v1\/music\/songs$/, () => json(sampleMusic.songs())],
  ["GET", /^\/v1\/music\/songs\/([^/]+)$/, (m) => json(sampleMusic.song(m[1]!))],
  ["POST", /^\/v1\/music\/queries$/, async (_m, r) => json(sampleMusic.find(((await r.json()) as { words: string }).words))],
  ["POST", /^\/v1\/music\/operations$/, async (_m, r) => json(sampleMusic.operate((await r.json()) as Parameters<typeof sampleMusic.operate>[0]))],
  ["GET", /^\/v1\/graph\/drafts$/, () => { const all = draftList(); return json(all.length ? ok(page(all, "made_at desc,id desc")) : nothing()); }],
  ["GET", /^\/v1\/graph\/drafts\/([^/]+)$/, (m) => { const found = draftItem(decodeURIComponent(m[1]!)); return json(found ? ok(found) : nothing()); }],
  ["GET", /^\/v1\/graph\/offers\/([^/]+)$/, (m) => { const found = offerItem(decodeURIComponent(m[1]!)); return json(found ? ok(found) : nothing()); }],
  ["GET", /^\/v1\/graph\/threads$/, (_m, _r, url) => {
    const [since, until, room] = ["since", "until", "room"].map((name) => url.searchParams.get(name)) as [string | null, string | null, string | null];
    const items = (since || until ? sampleComing(since, until) : sampleThreads())
      .filter((t) => t.state === "open" && (!room || t.room?.id === room))
      .map(({ rests_on: _r, happened: _h, ...item }) => item);
    return json(ok(page(items, since || until ? "event_begins_at,id" : "owed_soonest")));
  }],
  ["GET", /^\/v1\/graph\/threads\/([^/]+)$/, (m) => {
    const found = sampleThreads().find((t) => t.id === decodeURIComponent(m[1]!));
    return json(found ? ok(found) : nothing());
  }],
  ["POST", /^\/v1\/sign-in\/code$/, () => json({ challenge_id: "challenge-sample" })],
  ["POST", /^\/v1\/sign-in\/session$/, async (_m, r) => {
    const body = (await r.json()) as { code: string };
    if (body.code.trim() !== CODE) return json({ error: "That code is not right, or it has expired." }, 401);
    demo.signedIn.set(true);
    sampleState.signedInAgain = true;
    return json({ expires_at: new Date(Date.now() + 14 * 86_400_000).toISOString() });
  }],
  ["POST", /^\/v1\/sign-in\/ways$/, () => json({ code_platforms: ["signal", "whatsapp"], codes_unavailable: false, passkey: true, providers: ["discord", "telegram"] } satisfies S["sign_in.ways.response"])],
  ["POST", /^\/v1\/sign-in\/passkey$/, () => json({ ceremony: "ceremony-sample", options: asks() })],
  // It comes back at once, without going to the platform.
  ["POST", /^\/v1\/sign-in\/provider$/, () => json({ ceremony: "ceremony-provider", url: `${location.origin}/self-service/methods/oidc/callback?code=sample&state=sample` })],
  ["POST", /^\/v1\/sign-in\/(?:passkey|provider)-session$/, () => {
    demo.signedIn.set(true);
    sampleState.signedInAgain = true;
    return json({ expires_at: new Date(Date.now() + 14 * 86_400_000).toISOString() });
  }],
  ["POST", /^\/v1\/sign-in\/proof$/, async (_m, r) => {
    if (!demo.signedIn.get()) return json({ error: "unauthorized" }, 401);
    const shown = (await r.json()) as S["sign_in.proof.request"];
    if (shown.kind !== "passkey" && shown.code !== CODE) return json({ error: "refused" }, 403);
    sampleState.signedInAgain = true;
    // What is given and taken back keeps its own proof until its operations have a route.
    await access.prove();
    return json({ until: new Date(Date.now() + 5 * 60_000).toISOString() });
  }],
  ["POST", /^\/v1\/sign-in\/set-up(-passkey|-session)?$/, async (m, r) => {
    const at = await import("./begin"), body = await r.json(), { status, body: said } = m[1] === "-passkey" ? at.askPasskey(body, makes()) : m[1] ? at.beginSession(body) : at.openLink(body);
    return json(said, status);
  }],
  ["POST", /^\/v1\/sign-in\/new-proof$/, async (_m, r) => {
    if (!demo.signedIn.get()) return json({ error: "unauthorized" }, 401);
    if (!sampleState.signedInAgain) return unproven();
    const { kind } = (await r.json()) as S["sign_in.new-proof.request"], none = { options: null, secret: null, qr: null };
    return json({ ceremony: "ceremony-new", ...none, ...(kind === "passkey" ? { options: makes() } : { secret: "SAMPLENOTAREALSECRETSAMPLENOTARE", qr: SQUARES }) });
  }],
];

export async function sampleFetch(input: Request): Promise<Response> {
  const url = new URL(input.url, location.origin);
  if (demo.offline.get()) throw new TypeError("offline");
  const signInStep = url.pathname.startsWith("/v1/sign-in/");
  if (!demo.signedIn.get() && !signInStep) return json({ error: "not signed in" }, 401);
  const named = input.headers.get("Nora-Person");
  if (named && named !== people.you.id) return json({ error: "different_person" }, 403);
  for (const [method, pattern, handle] of [...routes, ...handOffs]) {
    const match = pattern.exec(url.pathname);
    if (!match || method !== input.method) continue;
    // Who is here and in which rooms is known in any case, or there would be no page to look at.
    if (!(method === "GET" || url.pathname.endsWith("/queries")) || /\/(identities\?limit=1|rooms)$/.test(url.pathname + url.search)) return handle(match, input, url);
    const answer = await answered(() => handle(match, input, url));
    const how = demo.answers.get();
    if (!answer.ok || how === "now" || how === "late") return answer;
    if (how === "nothing") return json(url.pathname === "/v1/music/lists" ? sampleMusic.empty(url.searchParams.get("unit")!) : nothing());
    return json({ outcome: "unavailable", when: new Date().toISOString(), payload: null }, 503);
  }
  return json({ error: "not in the sample" }, 404);
}
