// Answers the client's requests from the sample, as the door would, for routes that exist. What no route serves yet is answered in ./proposed.ts instead.
import { answered, demo } from "../demo";
import * as circle from "./circle";
import { nothing, ok, page, people } from "./common";
import { sampleDay } from "./days";
import { approve, draftItem, draftList } from "./drafts";
import { fileItem, files } from "./files";
import { healthList, interruptionList } from "./health";
import { skillList, toolList } from "./herself";
import { access, changeList, holderList, peopleList, resourceList, statementList } from "./manage";
import * as merged from "./merged";
import { sampleMusic } from "./music";
import { offerItem, pickOffer } from "./offers";
import { sampleLines, sampleSay } from "./proposed";
import { announce, sampleState } from "./state";
import { sampleComing, sampleThreads } from "./threads";
import { samplePlaces } from "./days";
import type { components } from "../contract.gen";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

/** One page of a list, or that the place to go on from is gone. */
const paged = (answer: unknown) => (answer ? json(answer) : json({ error: "invalid_cursor" }, 400));

/** What Nora holds is much, so it is told only when somebody asks for it. */
const told = async () => { await new Promise((go) => setTimeout(go, 60)); return import("./graph"); };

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

type Handler = (match: RegExpExecArray, request: Request, url: URL) => Promise<Response> | Response;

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
  ["GET", /^\/v1\/management\/resources$/, () => json(resourceList())],
  ["GET", /^\/v1\/management\/statements$/, (_m, _r, url) => json(statementList(url.searchParams.get("resource")!))],
  ["GET", /^\/v1\/management\/subjects$/, (_m, _r, url) => paged(holderList(url.searchParams.get("within")!, { action: url.searchParams.getAll("action"), cursor: url.searchParams.get("cursor"), limit: Number(url.searchParams.get("limit")) }))],
  ["POST", /^\/v1\/management\/queries$/, async (_m, r) => {
    const { collection, within, words, cursor, limit } = (await r.json()) as { collection: "subjects" | "people"; within: string; words: string; cursor: string | null; limit: number };
    return paged((collection === "people" ? peopleList : holderList)(within, { named: words, cursor, limit }));
  }],
  // The sample's days are made on this device's own clock, so that is the one it names.
  ["GET", /^\/v1\/system\/installations$/, () => json(ok(page([{ id: "installation", timezone: new Intl.DateTimeFormat().resolvedOptions().timeZone, map_seconds: 30 * 86_400 }], "id")))],
  ["GET", /^\/v1\/management\/people$/, (_m, _r, url) => paged(peopleList(url.searchParams.get("within")!, { cursor: url.searchParams.get("cursor"), limit: Number(url.searchParams.get("limit")) }))],
  ["GET", /^\/v1\/management\/changes$/, (_m, _r, url) => paged(changeList(url.searchParams.get("within")!, { person: url.searchParams.get("person")!, cursor: url.searchParams.get("cursor"), limit: Number(url.searchParams.get("limit")) }))],
  ["GET", /^\/v1\/system\/health$/, () => json(healthList())],
  ["GET", /^\/v1\/system\/health\/([^/]+)\/interruptions$/, (m) => json(interruptionList(decodeURIComponent(m[1]!)))],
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
  ["GET", /^\/v1\/files\/documents$/, (_m, _r, url) => json(merged.documents(url.searchParams.get("state") ?? "active"))],
  ["GET", /^\/v1\/files\/documents\/([^/]+)$/, (m) => json(merged.documentItem(m[1]!) ?? nothing())],
  ["GET", /^\/v1\/files\/documents\/([^/]+)\/revisions$/, (m) => json(merged.revisions(m[1]!))],
  ["GET", /^\/v1\/files\/documents\/([^/]+)\/revisions\/([^/]+)$/, (m) => json(merged.revision(m[1]!, Number(m[2])) ?? nothing())],
  ["POST", /^\/v1\/files\/queries$/, async (_m, r) => {
    const body = (await r.json()) as { words: string; state: string };
    return json(merged.documentSearch(body.words, body.state));
  }],
  ["POST", /^\/v1\/files\/operations$/, async (_m, r) => json(merged.changeDocument((await r.json()) as Parameters<typeof merged.changeDocument>[0]))],
  ["GET", /^\/v1\/files\/exports$/, () => json(files())],
  ["GET", /^\/v1\/files\/exports\/([^/]+)$/, (m) => json(fileItem(decodeURIComponent(m[1]!)) ?? nothing())],
  ["POST", /^\/v1\/management\/operations$/, async (_m, r) => {
    const op = (await r.json()) as components["schemas"]["management_operations.grant"] | components["schemas"]["management_operations.retract"] | { id: string; kind: "end_session"; subject: string } | { id: string; kind: "turn_off_recognition" | "turn_on_recognition" } | Parameters<typeof circle.wear>[0];
    if (op.kind === "profile") return json(circle.wear(op));
    if (op.kind === "grant" || op.kind === "retract") {
      const said = await access.change(op);
      if (said === "unproven") return json({ error: "fresh_proof_required", step: "second_factor", steps: ["passkey"] }, 403);
      return json({ ...ok({ id: op.id, kind: op.kind, subject: op.subject, recorded_at: new Date().toISOString(), ...said }), outcome: said.outcome }, said.outcome === "unavailable" || said.outcome === "uncertain" ? 503 : 200);
    }
    if (op.kind !== "end_session") {
      const on = op.kind === "turn_on_recognition";
      if (on && !sampleState.signedInAgain) return json({ error: "fresh_proof_required", step: "sign_in" }, 403);
      sampleState.recognition = { state: on ? "on" : "off", since: new Date().toISOString() };
      announce("you");
      return json({ ...ok({ id: op.id, kind: op.kind, subject: null, outcome: "complete", reason: null }), outcome: "complete" });
    }
    sampleState.endedSessions.add(op.subject);
    if (op.subject === "session-here") demo.signedIn.set(false);
    announce("you");
    return json({ ...ok({ id: op.id, kind: op.kind, subject: op.subject, outcome: "complete", reason: null }), outcome: "complete" });
  }],
  ["GET", /^\/v1\/graph\/messages$/, (_m, _r, url) => json(ok(sampleLines(url.searchParams.get("cursor"))))],
  ["POST", /^\/v1\/intake\/operations$/, async (_m, r) => {
    const { kind, ...said } = (await r.json()) as components["schemas"]["message_operations.message"] | { id: string; kind: "dispute" | "forget" | "stop"; unit: string; subject: string } | { id: string; kind: "approval" | "pick"; subject: string; option: string };
    if (/_place$/.test(kind)) return json(circle.onPlace({ kind, ...said } as unknown as Parameters<typeof circle.onPlace>[0]));
    if ("subject" in said && !("unit" in said && kind !== "stop")) return json(operated(kind as "stop" | "approval" | "pick", said));
    if ("subject" in said) {
      if (kind === "forget" && !sampleState.signedInAgain) return json({ error: "fresh_proof_required", step: "sign_in" }, 403);
      const { id, unit, subject } = said;
      const known = merged.held().some((c) => c.id === subject) && !(kind === "dispute" && sampleState.hidden.has(subject));
      const done = sampleState.intake.get(id) ?? { outcome: known ? "complete" as const : "rejected" as const, reason: known ? null : "no_such_claim" as const };
      sampleState.intake.set(id, done);
      if (done.outcome === "complete") { sampleState.hidden.add(subject); announce("you"); }
      return json({ ...ok({ id, kind, unit, subject, ...done, recorded_at: new Date().toISOString() }), outcome: done.outcome });
    }
    const { about } = said;
    const { line, at } = sampleSay({ ...said, about: about && { ...about, name: await named(about) } });
    return json({ ...ok({ id: said.id, kind, subject: line, outcome: "complete", recorded_at: at }), outcome: "complete" });
  }],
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
    if (body.code.trim() !== "246810") return json({ error: "That code is not right, or it has expired." }, 401);
    demo.signedIn.set(true);
    sampleState.signedInAgain = true;
    return json({ expires_at: new Date(Date.now() + 14 * 86_400_000).toISOString() });
  }],
];

export async function sampleFetch(input: Request): Promise<Response> {
  const url = new URL(input.url, location.origin);
  if (demo.offline.get()) throw new TypeError("offline");
  const signInStep = url.pathname.startsWith("/v1/sign-in/");
  if (!demo.signedIn.get() && !signInStep) return json({ error: "not signed in" }, 401);
  const named = input.headers.get("Nora-Person");
  if (named && named !== people.you.id) return json({ error: "different_person" }, 403);
  for (const [method, pattern, handle] of routes) {
    const match = pattern.exec(url.pathname);
    if (!match || method !== input.method) continue;
    // Who is here and in which rooms is known in any case, or there would be no page to look at.
    if (!(method === "GET" || url.pathname.endsWith("/queries")) || /\/(identities\?limit=1|rooms)$/.test(url.pathname + url.search)) return handle(match, input, url);
    const answer = await answered(() => handle(match, input, url));
    const how = demo.answers.get();
    if (!answer.ok || how === "now" || how === "late") return answer;
    return how === "nothing" ? json(nothing()) : json({ outcome: "unavailable", when: new Date().toISOString(), payload: null }, 503);
  }
  return json({ error: "not in the sample" }, 404);
}
