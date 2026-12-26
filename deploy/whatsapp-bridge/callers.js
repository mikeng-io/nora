/**
 * Who may ask this bridge: Nora, the projection publisher and the operator, each by a credential of
 * its own. The bridge holds what recognises one and never the credential itself, as
 * `nora/web/v1/services.py` does.
 */
import { createHash, timingSafeEqual } from 'node:crypto';

const CREDENTIAL = /^nora_service_[A-Za-z0-9_-]{43}$/;
const RECOGNISER = /^sha256:([0-9a-f]{64})$/;

export const RECOGNISER_ENV = 'NORA_BRIDGE_RECOGNISER';

/** A caller reaches only what stands here; the rest does not exist for it. */
export const NORA = { name: 'nora', kind: 'service', operates: true,
  reads: (contract) => contract === 'platform' || contract === 'system' };
const PROJECTION = { name: 'bridge-projection', kind: 'service', operates: false,
  reads: (contract, collection) => contract === 'platform'
    && ['own-accounts', 'rooms'].includes(collection) };
const OPERATOR = { name: 'operator', kind: 'operator', operates: false,
  reads: (contract) => contract === 'system' };

export class Callers {
  #entries;

  /** `registered` holds pairs of a caller and its recogniser; a malformed or shared one throws. */
  constructor(registered) {
    this.#entries = registered.map(([caller, recogniser]) => {
      const digest = RECOGNISER.exec(recogniser)?.[1];
      if (!digest) throw new Error(`${caller.name}: its recogniser is not \`sha256:\` and 64 lowercase hex digits`);
      return [Buffer.from(digest, 'hex'), caller];
    });
    if (new Set(this.#entries.map(([digest]) => digest.toString('hex'))).size < registered.length) {
      throw new Error('two callers share one credential');
    }
  }

  get knowsNora() { return this.#entries.some(([, caller]) => caller.name === NORA.name); }

  /** Whose credential this is, or null. Each is compared, so the time taken tells nothing. */
  identify(authorization) {
    const credential = /^Bearer (.*)$/.exec(authorization ?? '')?.[1];
    if (!credential || !CREDENTIAL.test(credential)) return null;
    const presented = createHash('sha256').update(credential).digest();
    let found = null;
    for (const [digest, caller] of this.#entries) {
      if (timingSafeEqual(digest, presented)) found = caller;
    }
    return found;
  }
}

/** Whoever has a recogniser in the environment, each with it. */
export function registeredIn(env) {
  return [
    [NORA, env[RECOGNISER_ENV]],
    [PROJECTION, env.NORA_BRIDGE_PROJECTION_RECOGNISER],
    [OPERATOR, env.NORA_BRIDGE_OPERATOR_RECOGNISER],
  ].map(([caller, said]) => [caller, said?.trim()]).filter(([, recogniser]) => recogniser);
}
