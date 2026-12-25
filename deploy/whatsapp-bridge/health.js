/**
 * The four parts of the bridge's health, each well or with one word for why not
 * (docs/design/platform/liveness.md).
 */
const part = (id, reason, state = 'unavailable') => ({ id, state: reason ? state : 'ok', reason,
  last_event_age_seconds: null, set_aside: null, set_aside_oldest_seconds: null });

/**
 * `signedIn` until WhatsApp shuts the account out; `connected` while its connection is open; `broken`
 * once the journal can't be written; `unknown` is why nobody can say which rooms are allowed, and
 * `stale` that the list is old; `queue` that Redis answers.
 */
export function healthParts({ signedIn, connected, broken, unknown, stale, queue }) {
  const session = !signedIn ? 'signed_out' : connected ? null : 'reconnecting';
  // Nora takes an ill capture for what a person must mend. While the session is away nothing
  // arrives, which is no fault of the capture, unless its journal is why the session ended.
  const capture = broken ? part('capture', 'journal_broken')
    : session ? part('capture', null)
      : unknown ? part('capture', unknown)
        : part('capture', stale ? 'list_stale' : null, 'degraded');
  return [part('session', session), part('sign-in', signedIn ? null : 'signed_out'), capture,
    part('hand-over', queue ? null : 'queue_unreachable', 'degraded')];
}
