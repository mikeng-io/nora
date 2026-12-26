// `node --import ./testing/stand_in.mjs bridge.js …` runs the bridge as it is, with WhatsApp's
// socket and nothing else of the library replaced, and with a second full caller to be told apart.
import { registerHooks } from 'node:module';

const INSTEAD = {
  '@whiskeysockets/baileys': './baileys.mjs',
  ...(process.env.STAND_IN_OTHER_RECOGNISER ? { './callers.js': './callers.mjs' } : {}),
};

registerHooks({
  resolve(specifier, context, next) {
    if (context.parentURL?.endsWith('/bridge.js') && Object.hasOwn(INSTEAD, specifier)) {
      return { url: new URL(INSTEAD[specifier], import.meta.url).href, shortCircuit: true };
    }
    return next(specifier, context);
  },
});
