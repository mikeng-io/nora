/**
 * How each act is done on WhatsApp. `confirmed`: Baileys' sendMessage RESOLVED with a stanza.
 * `rejected`: refused before any upstream bytes. `uncertain`: it may have gone out and nobody knows
 * how it ended, so it is never read as success and never done again.
 */
import { isValidTargetJid, isGroupJid, isOfChat, jidUserDigits, buildMediaPayload, timestampMs } from './bridge_helpers.js';
import { lidForm } from './wa_jid.js';

export class ActionRejected extends Error {
  constructor(kind, message) { super(message); this.kind = kind; }
}

function targetJid(request) {
  const t = request?.target;
  if (!t || typeof t !== 'object') throw new ActionRejected('bad_request', 'missing target');
  const { kind, id } = t;
  if (typeof id !== 'string' || !isValidTargetJid(id)) {
    throw new ActionRejected('bad_request', 'invalid target id');
  }
  if (kind === 'group' && !isGroupJid(id)) {
    throw new ActionRejected('bad_request', 'target.kind=group but id is not a group JID');
  }
  if (kind === 'dm' && (isGroupJid(id) || jidUserDigits(id) === '')) {
    throw new ActionRejected('bad_request', 'target.kind=dm but id is not a person JID');
  }
  return id;
}

/** The mention's platform address: `"+852…"` → phone JID, bare digits → LID. */
export function recipientToJid(recipient) {
  const s = String(recipient || '');
  if (!s) return null;
  if (s.includes('@')) return s;
  if (s.startsWith('+')) {
    const digits = s.slice(1);
    return /^\d+$/.test(digits) ? `${digits}@s.whatsapp.net` : null;
  }
  const digits = lidForm(s);
  return digits ? `${digits}@lid` : null;
}

function mentionJids(mentions) {
  const out = [];
  for (const m of Array.isArray(mentions) ? mentions : []) {
    const jid = m && recipientToJid(m.recipient);
    if (jid && !out.includes(jid)) out.push(jid);
  }
  return out;
}

/** WhatsApp Help Center: 2 to 12 options of up to 100 characters, a question of up to 255. */
const POLL = { minOptions: 2, maxOptions: 12, optionMax: 100, questionMax: 255 };

/**
 * The message `id` as the bridge saw it in the chat `jid`, or null for one it no longer remembers.
 * The right to act is for one room, so a message known from another alone ends the act.
 */
function messageIn(ctx, jid, id) {
  const here = ctx.recentMessages.getBound(id, (entry) => isOfChat(entry, jid, ctx));
  if (!here && ctx.recentMessages.getBound(id, () => true)) {
    throw new ActionRejected('other_room', 'the message is of another room');
  }
  return here;
}

/** The files of one send, all looked for before one is read: together no more than one may have. */
function filesOf(atts, custody) {
  let size = 0;
  for (const a of atts) {
    const one = custody.size(a?.key);
    if (one === null) throw new ActionRejected('attachment', 'custody key absent');
    size += one;
  }
  if (size > custody.maxBytes) throw new ActionRejected('files_too_large', 'the files are too large together');
  return atts.map((a) => custody.read(a.key));
}

/**
 * Op executors. `ctx`: { sock, sendWithTimeout, attachments, recentMessages,
 * self {phone,lid} }. Validation throws ActionRejected BEFORE the wire;
 * anything thrown after sendMessage is in flight is the caller's `uncertain`.
 */
export const executors = {
  async send(request, ctx) {
    const jid = targetJid(request);
    const atts = Array.isArray(request.attachments) ? request.attachments : [];
    const text = typeof request.text === 'string' ? request.text : '';
    const mentions = mentionJids(request.mentions);
    if (!text && atts.length === 0) {
      throw new ActionRejected('bad_request', 'send needs text or attachments');
    }
    const payloads = [];
    let captionUsed = false;
    const files = atts.length ? filesOf(atts, ctx.attachments) : [];
    for (const [i, a] of atts.entries()) {
      const bytes = files[i];
      if (!bytes) throw new ActionRejected('attachment', 'custody key absent');
      const top = String(a.media_type || '').split(';', 1)[0].split('/', 1)[0].toLowerCase();
      const mediaType = { image: 'image', video: 'video', audio: 'audio' }[top] || 'document';
      const animated = a.animated === true;
      if (animated && mediaType !== 'video') {
        throw new ActionRejected('bad_request', 'only a video is marked as an animation');
      }
      // The caption goes on the FIRST payload that can carry it — one copy
      // of the text, never repeated across every attachment stanza.
      const caption = !captionUsed && mediaType !== 'audio' && text ? text : undefined;
      if (caption) captionUsed = true;
      const payload = buildMediaPayload({
        mediaType, buffer: bytes, animated,
        filename: typeof a.file_name === 'string' ? a.file_name : undefined,
        caption, mimetype: typeof a.media_type === 'string' ? a.media_type : undefined,
      });
      if (!payload) throw new ActionRejected('bad_request', `unmappable media_type ${a.media_type}`);
      payloads.push(payload);
    }
    if (text && !captionUsed && payloads.length) {
      // Every attachment payload was captionless (audio/sticker) — the text
      // goes out as its own message first, the same thing a person would do.
      payloads.unshift({ text });
    } else if (payloads.length === 0) {
      payloads.push({ text });
    }
    if (mentions.length) {
      for (const p of payloads) p.mentions = mentions;
    }
    // A reply is best-effort: attach the quoted stub only while the parent's
    // stanza is still in the recent-message cache.
    const quotedId = request.quote && typeof request.quote === 'object'
      ? request.quote.platform_message_id : null;
    const cached = messageIn(ctx, jid, quotedId);
    const opts = cached?.raw ? { quoted: cached.raw } : {};

    const sent = [];
    for (const payload of payloads) {
      const one = await ctx.sendWithTimeout(jid, payload, opts);
      if (one?.key?.id) {
        sent.push(one);
        ctx.recentMessages.remember(one);
      }
    }
    // The first is the one handle of them all, and the time is its own.
    return { platform_ref: sent[0]?.key.id ?? null, platform_refs: sent.map((one) => String(one.key.id)),
      platform_ms: timestampMs(sent[0]?.messageTimestamp) };
  },

  async react(request, ctx) {
    const jid = targetJid(request);
    const toMessageId = String(request.to_message_id || '');
    if (!toMessageId) throw new ActionRejected('bad_request', 'react needs to_message_id');
    const remove = Boolean(request.remove);
    const emoji = typeof request.emoji === 'string' ? request.emoji : '';
    if (!remove && !emoji) throw new ActionRejected('bad_request', 'react needs emoji or remove:true');

    const cached = messageIn(ctx, jid, toMessageId);
    let key = cached?.key || null;
    if (!key) {
      const author = String(request.to_author || '');
      const fromMe = author !== '' && ctx.selfAliases.has(author);
      key = { remoteJid: jid, id: toMessageId, fromMe };
      if (!fromMe && isGroupJid(jid) && author) {
        key.participant = recipientToJid(author);
      }
    }
    const sent = await ctx.sendWithTimeout(jid, { react: { text: remove ? '' : emoji, key } });
    return { platform_ref: sent?.key?.id || toMessageId, platform_ms: timestampMs(sent?.messageTimestamp) };
  },

  async poll(request, ctx) {
    const jid = targetJid(request);
    const name = typeof request.question === 'string' ? request.question : '';
    const values = Array.isArray(request.options) ? request.options.map(String) : [];
    if (!name.trim() || name.length > POLL.questionMax || values.length < POLL.minOptions
        || values.length > POLL.maxOptions || values.some((v) => !v || v.length > POLL.optionMax)) {
      throw new ActionRejected('bad_request', 'poll outside limits');
    }
    // selectableCount 1 is single choice; the option count lets each person pick any number.
    const selectableCount = request.multiple ? values.length : 1;
    const sent = await ctx.sendWithTimeout(jid, { poll: { name, values, selectableCount } });
    const id = sent?.key?.id ? String(sent.key.id) : null;
    if (id) {
      // Her own send is never upserted as `notify`: cache its secret so members' votes decrypt,
      // and record the definition through the same normaliser a member's poll goes through.
      ctx.recentMessages.remember(sent);
      await ctx.captureOwn?.(sent);
    }
    return { platform_ref: id, platform_refs: id ? [id] : [], platform_ms: timestampMs(sent?.messageTimestamp) };
  },

  async edit(request, ctx) {
    const jid = targetJid(request);
    const ref = String(request.message_id || '');
    const text = typeof request.text === 'string' ? request.text : '';
    if (!ref) throw new ActionRejected('bad_request', 'edit needs message_id');
    if (!text) throw new ActionRejected('bad_request', 'edit needs text');
    messageIn(ctx, jid, ref);
    const sent = await ctx.sendWithTimeout(jid, { text, edit: { id: ref, fromMe: true, remoteJid: jid } });
    return { platform_ref: sent?.key?.id || ref, platform_ms: timestampMs(sent?.messageTimestamp) };
  },

  async typing(request, ctx) {
    const jid = targetJid(request);
    await ctx.sock.sendPresenceUpdate('composing', jid);
    return { platform_ref: null, platform_ms: null };
  },
};

/**
 * Do one act once: write it down, do it, write down how it ended. Answers `{state, platform_ref,
 * platform_refs, platform_ms, error}`; `unavailable` is said only of what was not begun.
 * `onReserved` is told when the act is written down, or was before.
 */
export async function runAction({ store, ctx, actionId, owner, op, request, metrics, tracer, parent = null, onReserved = null }) {
  const span = tracer?.startSpan('bridge.action.attempt', {
    kind: 'producer',
    parent,
    attributes: { 'nora.trace_kind': 'queue', 'bridge.op': op, 'bridge.owner_kind': owner?.kind || 'unknown' },
  });
  const out = await runActionInner({ store, ctx, actionId, owner, op, request, metrics, onReserved });
  span?.setAttribute?.('bridge.action.state', out.state);
  span?.end?.(out.state === 'confirmed' ? null : out.state);
  return out;
}

const NOTHING = { platform_ref: null, platform_refs: null, platform_ms: null, error: null };
const ended = (state, kind) => ({ ...NOTHING, state, error: { kind, message: 'bridge operation failed' } });

async function runActionInner({ store, ctx, actionId, owner, op, request, metrics, onReserved }) {
  const count = (state) => metrics?.inc('bridge_action_total', { op, state });
  let taken;
  try {
    if (!store) throw new Error('no ledger');
    // Asked while the act is taken: what was done before is told also while WhatsApp is away.
    taken = await store.reserve({ actionId, owner, op, request, ready: () => ctx.connected?.() !== false });
  } catch {
    count('unavailable'); // it was not written down, so nothing was done
    return ended('unavailable', 'store_unavailable');
  }
  onReserved?.();
  switch (taken.verdict) {
    case 'replay': {
      const { state, platform_ref, platform_refs, platform_ms, error } = taken.row;
      return { state, platform_ref, platform_refs, platform_ms, error };
    }
    case 'not_ready': count('unavailable'); return ended('unavailable', 'not_connected');
    case 'conflict': count('conflict'); return ended('rejected', 'conflict');
    case 'denied': count('fenced'); return ended('rejected', 'owner');
    default:
  }
  let out;
  try {
    const done = await executors[op](request, ctx);
    out = { ...NOTHING, state: 'confirmed', platform_ref: done.platform_ref,
      platform_refs: done.platform_refs ?? null, platform_ms: done.platform_ms };
  } catch (err) {
    // Refused before any bytes left, or else nobody knows.
    out = err instanceof ActionRejected ? ended('rejected', err.kind) : ended('uncertain', 'transport');
  }
  try {
    await store.finish(actionId, out.state, { platformRef: out.platform_ref, platformMs: out.platform_ms,
      platformRefs: out.platform_refs, error: out.error });
  } catch {
    // Its row says that it began and not how it ended, so nothing better may be told now.
    out = ended('uncertain', 'store');
  }
  count(out.state);
  return out;
}
