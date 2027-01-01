/**
 * What Nora asks of WhatsApp, recorded in `bridge_action` before it is done, by the rules of
 * `nora/platform/bridge/operations.py`. A row keeps the words it always had: an act that was
 * recorded before, and is sent again, is then still the same act and is not done twice.
 */
import { runAction } from './actions.js';
import { NORA } from './callers.js';

const OPS = { show_typing: 'typing' };
const KINDS = { typing: 'show_typing' };
/** The contract's words for what the rows call otherwise. */
const REASONS = { attachment: 'no_such_file', conflict: 'operation_conflict', owner: 'not_authorised', fenced: 'not_authorised' };
const ENDED = { confirmed: 'complete', rejected: 'rejected', uncertain: 'uncertain' };
const LINKING = new Set(['starting', 'showing', 'joining']);

/** An operation in the words of its row. */
function requestOf(op) {
  const room = op.room ?? op.subject;
  const target = { kind: op.direct ? 'dm' : 'group', id: room, thread: op.thread ?? '' };
  const ms = (at) => Date.parse(at);
  switch (op.kind) {
    case 'send': return {
      target, text: op.text,
      mentions: (op.mentions ?? []).map((m) => (
        { start: m.start, length: m.length, recipient: m.account, handle: m.handle })),
      styles: (op.styles ?? []).map((s) => ({ start: s.start, length: s.length, style: s.style.toUpperCase() })),
      preview: op.preview,
      attachments: (op.attachments ?? []).map((a) => ({ key: a.key, file_name: a.name, media_type: a.media_type,
        ...(a.animated ? { animated: true } : {}) })),
      quote: op.quote && { ts: ms(op.quote.sent_at), author_id: op.quote.account, platform_message_id: op.quote.id },
    };
    case 'edit': return { target, message_id: op.subject ?? '', text: op.text };
    case 'react': return { target, emoji: op.emoji, to_author: op.account,
      to_timestamp: op.sent_at ? ms(op.sent_at) : 0, to_message_id: op.subject ?? '', remove: op.remove };
    case 'poll': return { target, question: op.question, options: op.options, multiple: op.multiple };
    case 'show_typing': return { target };
    default: throw new TypeError('a kind without a row');
  }
}

/** An identity is its caller's alone; `/` is in no id the document allows. */
const actionId = (caller, id) => (caller.name === NORA.name ? id : `${caller.name}/${id}`);

const plain = { reason: null, authority: null, messages: [], sent_at: null, retry_after_seconds: null, linking: null };

/** A row in the contract's words; one without an end is pending here, or else nobody knows. */
function itemOf(id, row, underWay) {
  const kind = row.error?.kind ?? null;
  const asked = row.request;
  const denied = row.state === 'rejected' && kind === 'fenced';
  return { ...plain, id, kind: KINDS[row.op] ?? row.op,
    subject: asked.to_message_id || asked.message_id
      || (['react', 'edit'].includes(row.op) ? null : asked.target?.id ?? null),
    outcome: denied ? 'denied' : ENDED[row.state] ?? (underWay ? 'pending' : 'uncertain'),
    reason: REASONS[kind] ?? kind,
    recorded_at: new Date(row.created_at).toISOString(),
    authority: { kind: row.owner_kind, id: row.owner_id, generation: row.owner_generation },
    messages: row.platform_refs ?? (row.platform_ref ? [row.platform_ref] : []),
    sent_at: row.platform_ms == null ? null : new Date(Number(row.platform_ms)).toISOString() };
}

/** One that changed nothing, and is not recorded. */
const refused = (op, outcome, reason) => ({ outcome, payload: { ...plain, id: op.id, kind: op.kind,
  subject: op.subject ?? null, outcome, reason, recorded_at: new Date().toISOString() } });

/** How linking stands, in the contract's words; `uncertain` stays what it is. */
function linkItem(id, { state, code, at }) {
  const outcome = LINKING.has(state) ? 'pending'
    : { linked: 'complete', uncertain: 'uncertain' }[state] ?? 'rejected';
  return { ...plain, id, kind: 'relink', subject: null, outcome,
    reason: outcome === 'rejected' ? state : null,
    recorded_at: new Date(at ?? Date.now()).toISOString(),
    linking: outcome === 'pending' ? { state, code } : null };
}

const answer = (item) => ({ outcome: item.outcome, payload: item.outcome === 'uncertain' ? null : item });
const UNAVAILABLE = { outcome: 'unavailable', payload: null };
const UNCERTAIN = { outcome: 'uncertain', payload: null };

export class Operations {
  #deps;
  /** The acts this process is doing, each with a promise that ends once it is written down. */
  #underWay = new Map();

  /** `deps`: `store()` is the ledger or null, `ctx` what the executors work with, `links` the
   * linking of the account, `metrics`, `tracer`. */
  constructor(deps) { this.#deps = deps; }

  /** Resolves once no act is under way, also none whose caller has hung up. */
  async settled() {
    while (this.#underWay.size) await new Promise((resolve) => { setTimeout(resolve, 50); });
  }

  /** What became of an operation, which is done now if nobody asked for it before. */
  async submit(caller, op, { parent = null } = {}) {
    const id = actionId(caller, op.id);
    if (op.kind === 'relink') return this.#relink(id, op);
    if (this.#deps.links.peek(id)) return refused(op, 'rejected', 'operation_conflict');
    // A second one waits until the first is written down: only one of them may find it new.
    for (let other; (other = this.#underWay.get(id)) && !other.written;) await other.whenWritten;
    const first = !this.#underWay.has(id);
    let mine = null;
    if (first) {
      mine = { written: false };
      mine.whenWritten = new Promise((resolve) => {
        mine.write = () => { mine.written = true; resolve(); };
      });
      this.#underWay.set(id, mine);
    }
    try {
      const { ctx, metrics, tracer } = this.#deps;
      const store = this.#deps.store();
      const done = await runAction({ store, ctx, metrics, tracer, parent, actionId: id,
        owner: { kind: op.authority.kind, id: op.authority.id, generation: op.authority.generation ?? null },
        op: OPS[op.kind] ?? op.kind, request: requestOf(op), onReserved: () => mine?.write() });
      if (done.state === 'unavailable') return UNAVAILABLE;
      // Begun earlier and without an end, and nobody here is doing it: only its end is unknown.
      if (done.state === 'uncertain' || (mine && done.state === 'started')) return UNCERTAIN;
      if (done.error?.kind === 'owner') return refused(op, 'denied', REASONS.owner);
      if (done.error?.kind === 'conflict') return refused(op, 'rejected', REASONS.conflict);
      return answer(await this.#record(id, op.id) ?? UNCERTAIN);
    } catch {
      return UNCERTAIN; // it may have happened: never a failure
    } finally {
      if (mine) {
        mine.write();
        this.#underWay.delete(id);
      }
    }
  }

  /** The record of an identity, for the caller it was recorded for; null where there is none.
   * Throws when it can't be read. The bridge's own acts, such as a receipt, are nobody's. */
  async read(caller, operationId) {
    const id = actionId(caller, operationId);
    const linking = this.#deps.links.peek(id);
    return linking ? linkItem(operationId, linking) : this.#record(id, operationId);
  }

  async #record(id, operationId) {
    const underWay = this.#underWay.has(id); // before the row: it may end in between
    const store = this.#deps.store();
    if (!store) throw new Error('no ledger');
    const row = await store.get(id);
    return row && row.owner_kind !== 'event_receipt' ? itemOf(operationId, row, underWay) : null;
  }

  /** Asking again keeps it going and brings each new code. Its record is kept beside the session. */
  async #relink(id, op) {
    const { links } = this.#deps;
    if (!links.peek(id)) {
      let held;
      try { held = await this.#record(id, op.id); } catch { return UNAVAILABLE; }
      if (held) return refused(op, 'rejected', 'operation_conflict');
    }
    return answer(linkItem(op.id, await links.ask(id, { first: op.first === true })));
  }
}
