/** `bridge_action` / `bridge_work` access, the JS mirror of `nora/infra/sql/bridge_store.py` and
 * `nora/platform/bridge/actions.py::validate_owner`: a reservation and its owner check run in one
 * transaction, and an OTP send's text is redacted from the stored request and its hash. */
import { createHash } from 'node:crypto';
import { canonicalJson } from './canon.js';
import { eventId } from './envelope.js';

const TERMINAL = new Set(['confirmed', 'rejected', 'uncertain']);
const OTP_REDACTED = '[redacted]';
const UUID_SHAPE = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;

export function requestHash(request) {
  return createHash('sha256').update(canonicalJson(request), 'utf8').digest('hex');
}

/** What `bridge_action.request` persists and `request_hash` covers — the FULL
 * request rides the wire only; an `otp_challenge` send's `text` is a credential
 * that must not rest (Python's `stored_request`). */
function storedRequest(owner, request) {
  if (owner?.kind === 'otp_challenge' && request && 'text' in request) {
    return { ...request, text: OTP_REDACTED };
  }
  return request;
}

/** The durable evidence an `event_receipt` owner must name: every id under
 * which a journaled envelope's FROZEN receipt intent can be referenced —
 * the journaled `event_id` AND the canonical alias the producer computes
 * (`eventId(source_key, ...)`, rotation-stable). A journal record without
 * `react` carries no intent. */
export function receiptIntentIds(journal, { correlationKey, keyVersion } = {}) {
  const ids = new Set();
  for (const r of journal.recover()) {
    const env = r && r.envelope;
    if (!env || !r.react || typeof env.event_id !== 'string') continue;
    ids.add(env.event_id);
    if (correlationKey && typeof env.source_key === 'string') {
      try { ids.add(eventId(env.source_key, correlationKey, keyVersion)); }
      catch { /* an unreadable source key yields no alias */ }
    }
  }
  return ids;
}

/** `w-7` and bare `7` both name bridge_work.id = 7; anything else binds nothing. */
export function parseWorkId(ownerId) {
  const s = String(ownerId ?? '');
  const m = /^w-(\d+)$/.exec(s);
  if (m) return m[1];
  return /^\d+$/.test(s) ? s : null;
}

export class ActionStore {
  /** `pool` is a `pg.Pool` (or a test double with `.connect()`).
   * `receiptIntents` (optional, may be async) returns the journal-derived
   * set of event ids/digests whose envelopes carry a frozen receipt — the
   * producer evidence an `event_receipt` owner must name. Absent the
   * callable, every `event_receipt` owner denies: never fabricated. */
  constructor(pool, { platform, accountKey, receiptIntents = null }) {
    this.pool = pool;
    this.platform = platform;
    this.accountKey = accountKey;
    this.receiptIntents = receiptIntents;
  }

  /**
   * Take `actionId` for `request`, in one transaction with the check of whose work it is. The verdict
   * is `execute` (now started: do it, then finish()), `replay` with its `row` (begun before),
   * `conflict` (the id is spent on something else), or `denied` or `not_ready`: nothing is written.
   */
  async reserve({ actionId, owner, op, request, ready = () => true }) {
    // Over the stored form: a hash of an OTP send's full text gives its code back.
    const stored = storedRequest(owner, request);
    const hash = requestHash(stored);
    const client = await this.pool.connect();
    const end = async (how, answer) => { await client.query(how); return answer; };
    try {
      await client.query('BEGIN');
      const authority = await this.validateOwner(client, owner, request);
      if (authority.ok) {
        await client.query(
          `INSERT INTO bridge_action
             (action_id, platform, account_key, owner_kind, owner_id,
              owner_generation, op, request, request_hash, message_id)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
           ON CONFLICT (action_id) DO NOTHING`,
          [actionId, this.platform, this.accountKey, owner.kind, owner.id,
            owner.generation ?? null, op, JSON.stringify(stored), hash, authority.messageId ?? null]);
      }
      const row = (await client.query(
        'SELECT * FROM bridge_action WHERE action_id = $1 FOR UPDATE', [actionId])).rows[0];
      const same = row && row.request_hash === hash && row.platform === this.platform
        && row.account_key === this.accountKey && row.op === op
        && row.owner_kind === owner.kind && row.owner_id === owner.id;
      // What was done stands, also after the work that asked for it was claimed anew or ended.
      if (same && row.state !== 'prepared') return await end('COMMIT', { verdict: 'replay', row });
      if (!authority.ok) return await end('ROLLBACK', { verdict: 'denied', reason: authority.reason });
      if (!same) return await end('ROLLBACK', { verdict: 'conflict' });
      if (!ready()) return await end('ROLLBACK', { verdict: 'not_ready' });
      await client.query(
        "UPDATE bridge_action SET state='started', started_at=now() WHERE action_id = $1", [actionId]);
      return await end('COMMIT', { verdict: 'execute' });
    } catch (err) {
      try { await client.query('ROLLBACK'); } catch { /* already closed */ }
      throw err;
    } finally {
      client.release();
    }
  }

  /**
   * The closed typed authority check — the JS port of
   * `nora/platform/bridge/actions.py::validate_owner`, run under the
   * reservation's own transaction. `{ok:true, messageId}` or
   * `{ok:false, reason}` — a store failure THROWS so the route can answer
   * unavailable, never a silent deny.
   */
  async validateOwner(client, owner, request) {
    const target = request?.target?.id ?? null;
    if (owner.kind === 'work') {
      const workId = parseWorkId(owner.id);
      if (workId == null) return { ok: false, reason: 'malformed_work_id' };
      // Lock the work row: a concurrent claim's generation bump serializes
      // against this check.
      const wrow = (await client.query(
        `SELECT state, generation, platform, account_key, conversation_id,
                payload, (leased_until > now()) AS lease_live
         FROM bridge_work WHERE id = $1 FOR UPDATE`, [workId])).rows[0];
      if (!wrow) return { ok: false, reason: 'unknown_work' };
      if (wrow.platform !== this.platform || wrow.account_key !== this.accountKey) {
        return { ok: false, reason: 'platform_account_mismatch' };
      }
      if (typeof target !== 'string' || wrow.conversation_id !== target) {
        return { ok: false, reason: 'conversation_mismatch' };
      }
      if (wrow.state !== 'running') {
        return { ok: false, reason: 'work_not_running' };
      }
      if (wrow.generation !== owner.generation) {
        return { ok: false, reason: 'stale_generation' };
      }
      // The claim fence's second half: `generation` says WHICH claim, the
      // DB-clock lease says it is still ALIVE — a lease that lapsed before
      // the sweep ran is still a dead owner.
      if (wrow.lease_live !== true) {
        return { ok: false, reason: 'lease_expired' };
      }
      const tag = wrow.payload && typeof wrow.payload === 'object'
        ? wrow.payload.tag_id : null;
      const messageId = typeof tag === 'string' && tag
        ? await this.pendingOutbound(client, { conversationId: target, tagId: tag })
        : null;
      return { ok: true, messageId };
    }
    if (owner.kind === 'event_receipt') {
      const intents = this.receiptIntents ? await this.receiptIntents() : new Set();
      if (!intents.has(owner.id)) {
        return { ok: false, reason: 'no_journaled_receipt_intent' };
      }
      // Later-phase revocation: an event row that already closed cannot
      // collect another receipt (canonical digest, direct id or live alias).
      const ev = (await client.query(
        `SELECT e.state FROM bridge_event e
          LEFT JOIN bridge_event_alias a ON a.event_ref = e.id
         WHERE (e.source_digest = $1 OR e.id = $1 OR a.event_id = $1)
           AND e.platform = $2 AND e.account_key = $3`,
        [owner.id, this.platform, this.accountKey])).rows[0];
      if (ev && ev.state !== 'open') {
        return { ok: false, reason: 'receipt_event_terminal' };
      }
      return { ok: true, messageId: null };
    }
    if (owner.kind === 'otp_challenge') {
      if (!UUID_SHAPE.test(String(owner.id))) {
        return { ok: false, reason: 'malformed_otp_id' };
      }
      // The code must exist: a sender's `otp_claim` hash, or one recorded with the challenge.
      const ch = (await client.query(
        `SELECT platform FROM otp_challenge c
          WHERE c.challenge_id = $1::uuid AND c.expires_at > now()
            AND (c.code_hash IS NOT NULL OR EXISTS (
                 SELECT 1 FROM otp_claim k
                  WHERE k.challenge_id = c.challenge_id AND k.code_hash IS NOT NULL))`,
        [owner.id])).rows[0];
      if (!ch || ch.platform !== this.platform) {
        return { ok: false, reason: 'otp_unknown_expired_or_uncoded' };
      }
      const messageId = await this.pendingOutbound(client, {
        conversationId: target, tagId: `otp-${owner.id}` });
      if (messageId == null) {
        return { ok: false, reason: 'otp_no_pending_outbound' };
      }
      return { ok: true, messageId };
    }
    if (owner.kind === 'live_invocation') {
      if (!/^\d+$/.test(String(owner.id))) {
        return { ok: false, reason: 'malformed_live_id' };
      }
      const messageId = await this.pendingOutbound(client, {
        conversationId: target, rowId: owner.id });
      if (messageId == null) {
        return { ok: false, reason: 'live_no_pending_outbound' };
      }
      return { ok: true, messageId };
    }
    return { ok: false, reason: 'unknown_owner_kind' };
  }

  /**
   * The committed pending outbound audit row an action confirms — by
   * `otp-{challenge}`/`tag_id` or by direct row id — scoped to this
   * platform and the action's target conversation. `messages.is_nora` and
   * `delivery_status='pending'` are the app's seam, the same predicates
   * `actions.py::_pending_outbound` uses.
   */
  async pendingOutbound(client, { conversationId, tagId = null, rowId = null }) {
    const params = [this.platform, conversationId];
    let sql = `SELECT id FROM messages
       WHERE is_nora = 1 AND delivery_status = 'pending'
         AND platform = $1 AND conversation_id = $2`;
    if (tagId != null) {
      params.push(tagId);
      sql += ` AND raw_json::jsonb ->> 'tag_id' = $${params.length}`;
    }
    if (rowId != null) {
      params.push(rowId);
      sql += ` AND id = $${params.length}`;
    }
    const row = (await client.query(sql, params)).rows[0];
    return row ? Number(row.id) : null;
  }

  /**
   * Terminal or 'started' state write (`action_state`). Scoped to this
   * bridge's platform/account and CAS'd on a live reservation — a late
   * finish cannot overwrite a row that already reached a verdict.
   */
  async finish(actionId, state, { platformRef = null, platformMs = null, error = null, platformRefs = null } = {}) {
    if (state === 'prepared' || !['started', ...TERMINAL].includes(state)) {
      throw new Error(`bad action state ${state}`);
    }
    const res = await this.pool.query(
      `UPDATE bridge_action
         SET state=$4, platform_ref=$5, platform_ms=$6, error=$7,
             platform_refs=COALESCE($8, platform_refs),
             started_at = COALESCE(started_at, now()),
             completed_at = CASE WHEN $4 <> 'started' THEN now() ELSE completed_at END
       WHERE action_id = $1 AND platform = $2 AND account_key = $3
             AND state IN ('prepared','started')`,
      [actionId, this.platform, this.accountKey, state, platformRef, platformMs,
        error ? JSON.stringify(error) : null,
        platformRefs ? JSON.stringify(platformRefs) : null],
    );
    return res.rowCount;
  }

  /** The recorded row — this bridge's rows only. */
  async get(actionId) {
    const res = await this.pool.query(
      `SELECT * FROM bridge_action
       WHERE action_id = $1 AND platform = $2 AND account_key = $3`,
      [actionId, this.platform, this.accountKey]);
    return res.rows[0] || null;
  }

  /** The digests of the arrivals of this account whose recording in Nora is not over. */
  async unfinishedSources() {
    const res = await this.pool.query(
      `SELECT source_digest FROM bridge_event
       WHERE platform = $1 AND account_key = $2
         AND state NOT IN ('done', 'intentional_skip', 'failed_retained', 'uncertain')`,
      [this.platform, this.accountKey]);
    return new Set(res.rows.map((r) => String(r.source_digest)));
  }
}
