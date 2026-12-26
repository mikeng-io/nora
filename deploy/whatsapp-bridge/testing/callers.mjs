// The callers of the environment, and one more who may do all that Nora may.
import * as own from '../callers.js';

export * from '../callers.js';
export const registeredIn = (env) => [
  ...own.registeredIn(env), [{ ...own.NORA, name: 'another' }, env.STAND_IN_OTHER_RECOGNISER]];
