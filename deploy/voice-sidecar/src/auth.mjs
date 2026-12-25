// Who asks. A caller is known by a credential of its own, `nora auth service` issues it, and this
// process holds only what recognises it, as nora/web/v1/services.py does.
import { createHash, timingSafeEqual } from 'node:crypto';

const CREDENTIAL = /^nora_service_[A-Za-z0-9_-]{43}$/;
const RECOGNISER = /^sha256:[0-9a-f]{64}$/;

const digestOf = (credential) => createHash('sha256').update(credential, 'ascii').digest();

/**
 * `callers`: `{ name, recogniser, kinds, collections }`, where a set names what the caller may do
 * and read (`contract.name`) and null is all of it. Returns `identify(authorizationHeader)`.
 */
export function createCallers(callers) {
  const entries = callers.map(({ recogniser, ...caller }) => {
    if (!RECOGNISER.test(recogniser)) throw new Error(`the recogniser of ${caller.name} is not one \`nora auth service\` printed`);
    return { caller, digest: Buffer.from(recogniser.slice('sha256:'.length), 'hex') };
  });
  if (new Set(entries.map((e) => e.digest.toString('hex'))).size !== entries.length) {
    throw new Error('two callers share one credential');
  }
  return function identify(authorization) {
    if (typeof authorization !== 'string' || !authorization.startsWith('Bearer ')) return null;
    const credential = authorization.slice('Bearer '.length);
    if (!CREDENTIAL.test(credential)) return null;
    const presented = digestOf(credential);
    // Every one is compared, so how long it takes says nothing of which one matched.
    let found = null;
    for (const { caller, digest } of entries) if (timingSafeEqual(presented, digest)) found = caller;
    return found;
  };
}
