// Doubles the tests share: a Postgres that knows the ledger's statements, and the executors' world.
export function fakePg() {
  const actions = new Map();
  const works = new Map();   // id (string) → work row
  const events = new Map();  // id/digest/alias → {state, platform, account_key}
  const otps = new Map();    // challenge_id → {platform, expired, coded}
  const messages = new Map(); // id → pending-outbound row
  function handle(sql, params = []) {
    if (/^INSERT INTO bridge_action/.test(sql)) {
      const [action_id, platform, account_key, owner_kind, owner_id, owner_generation, op, request, request_hash, message_id] = params;
      if (!actions.has(action_id)) {
        actions.set(action_id, {
          action_id, platform, account_key, owner_kind, owner_id, owner_generation,
          op, request: JSON.parse(request), request_hash, state: 'prepared',
          platform_ref: null, platform_refs: null,
          platform_ms: null, error: null, message_id, created_at: new Date(),
        });
      }
      return { rows: [], rowCount: 0 };
    }
    if (/^SELECT \* FROM bridge_action WHERE action_id = \$1( FOR UPDATE)?$/.test(sql)) {
      return { rows: actions.has(params[0]) ? [{ ...actions.get(params[0]) }] : [] };
    }
    if (/^SELECT \* FROM bridge_action\n?\s*WHERE action_id = \$1 AND platform = \$2 AND account_key = \$3/.test(sql)
        || /^SELECT \* FROM bridge_action WHERE action_id = \$1 AND platform = \$2 AND account_key = \$3/.test(sql)) {
      const row = actions.get(params[0]);
      const scoped = row && row.platform === params[1] && row.account_key === params[2];
      return { rows: scoped ? [{ ...row }] : [] };
    }
    if (/^SELECT state, generation, platform, account_key, conversation_id,\n?\s*payload, \(leased_until > now\(\)\) AS lease_live\n?\s*FROM bridge_work/.test(sql)) {
      const w = works.get(String(params[0]));
      return { rows: w ? [{ ...w }] : [] };
    }
    if (/^SELECT e\.state FROM bridge_event/.test(sql)) {
      // Any spelling — digest, direct id, live alias — resolves one row.
      const ev = events.get(params[0]);
      const scoped = ev && ev.platform === params[1] && ev.account_key === params[2];
      return { rows: scoped ? [{ state: ev.state }] : [] };
    }
    if (/^SELECT platform FROM otp_challenge/.test(sql)) {
      const ch = otps.get(params[0]);
      // A challenge whose code no sender has made yet is not an owner (`coded: false`).
      return { rows: ch && !ch.expired && ch.coded !== false ? [{ platform: ch.platform }] : [] };
    }
    if (/^SELECT id FROM messages/.test(sql)) {
      const tagId = /tag_id' = \$\d/.test(sql) ? params[2] : null;
      const rowId = /AND id = \$\d/.test(sql) ? params[params.length - 1] : null;
      const rows = [...messages.values()].filter((m) =>
        m.is_nora === 1 && m.delivery_status === 'pending'
        && m.platform === params[0] && m.conversation_id === params[1]
        && (tagId == null || m.tag_id === tagId)
        && (rowId == null || String(m.id) === String(rowId)));
      return { rows: rows.map((m) => ({ id: m.id })) };
    }
    if (/^UPDATE bridge_action SET state='started'/.test(sql)) {
      actions.get(params[0]).state = 'started';
      return { rows: [], rowCount: 1 };
    }
    if (/^UPDATE bridge_action\n?\s*SET state=\$4/.test(sql)) {
      const [id, platform, account, state, ref, ms, error, refs] = params;
      const row = actions.get(id);
      const ok = row && row.platform === platform && row.account_key === account
        && (row.state === 'prepared' || row.state === 'started');
      if (ok) {
        row.state = state;
        row.platform_ref = ref;
        row.platform_ms = ms;
        row.error = error ? JSON.parse(error) : null;
        if (refs != null) row.platform_refs = JSON.parse(refs);
      }
      return { rows: [], rowCount: ok ? 1 : 0 };
    }
    if (sql === 'ROLLBACK') {
      // Only what this transaction put there is taken away; the fake runs one at a time.
      for (const [id, row] of actions) if (row.state === 'prepared') actions.delete(id);
    }
    if (/^(BEGIN|COMMIT|ROLLBACK)$/.test(sql)) return { rows: [] };
    throw new Error(`fake pg unhandled: ${sql.slice(0, 80)}`);
  }
  return {
    actions, works, events, otps, messages,
    query: handle,
    connect: async () => ({ query: handle, release() {} }),
  };
}

/** A running bridge_work row matching REQ's target on acct `accountKey`. */
export function workRow(generation, { accountKey = 'a', conversationId = null, tagId = null } = {}) {
  return {
    state: 'running', generation, platform: 'whatsapp', account_key: accountKey,
    conversation_id: conversationId ?? REQ.target.id,
    payload: tagId ? { tag_id: tagId } : {},
    lease_live: true,
  };
}

export const REQ = { target: { kind: 'dm', id: '85290000100@s.whatsapp.net' }, text: 'hi' };

export function fakeCtx() {
  const calls = [];
  const custody = new Map();
  const recent = new Map();
  return {
    calls, custody,
    sock: { sendPresenceUpdate: async (state, jid) => calls.push(['presence', state, jid]) },
    connected: () => true,
    sendWithTimeout: async (jid, payload, opts) => {
      calls.push(['send', jid, payload, opts]);
      return { key: { id: `S${calls.length}`, remoteJid: jid, fromMe: true },
        messageTimestamp: 1730300005 };
    },
    attachments: {
      read: (k) => custody.get(k) ?? null,
      maxBytes: 1 << 20,
    },
    // The cache's real interface is get/remember — a plain Map lies about it.
    recentMessages: {
      get: (k) => recent.get(k) ?? null,
      set: (k, v) => recent.set(k, v),
      remember(msg) { recent.set(msg?.key?.id, { raw: msg, key: msg?.key }); },
    },
    selfAliases: new Set(['+999']),
  };
}
