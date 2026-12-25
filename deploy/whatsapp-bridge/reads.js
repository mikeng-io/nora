/**
 * What WhatsApp can be asked, asked anew each time. `null` is «nobody can say», never «nobody» or
 * «nothing»; `NoSuchThing` is thrown where WhatsApp answered and has no such room.
 */
import { isGroupJid, jidDomain, jidUserDigits } from './bridge_helpers.js';
import { lidForm, parseJid, phoneForm } from './wa_jid.js';

export class NoSuchThing extends Error {}

const NOT_FOUND = 404;

/** Every id a participant is known by. What WhatsApp says of it goes before what the session keeps. */
function formsOf(participant, { lidToPhone = {}, phoneToLid = {} }) {
  const told = (domain) => (jidDomain(participant.id) === domain ? jidUserDigits(participant.id) : '');
  let phone = jidUserDigits(participant.phoneNumber) || told('s.whatsapp.net');
  let lid = jidUserDigits(participant.lid) || told('lid');
  phone ||= lidToPhone[lid] || '';
  lid ||= phoneToLid[phone] || '';
  return [phone && phoneForm(phone), lid && lidForm(lid)].filter(Boolean);
}

/** A member under WhatsApp's own word, which stays the same when another of its ids is learned. */
function member(participant, maps) {
  const accounts = formsOf(participant, maps);
  if (!accounts.length) return null;
  const digits = jidUserDigits(participant.id);
  const own = jidDomain(participant.id) === 'lid' ? lidForm(digits) : phoneForm(digits);
  return { id: accounts.includes(own) ? own : accounts[0], name: null, names: [], accounts, bot: null };
}

/** `socket()` is the open connection or null; `maps()` the session's phone and LID pairs. */
export function whatsappReads({ socket, maps, self }) {
  /** The group as WhatsApp describes it now, or null while it does not answer. */
  async function group(query) {
    if (query.within != null) throw new NoSuchThing('WhatsApp has no servers');
    const sock = socket();
    if (!sock) return null;
    if (!parseJid(query.room) || !isGroupJid(query.room)) throw new NoSuchThing('no group');
    try {
      return await sock.groupMetadata(query.room) || null;
    } catch (err) {
      if (err?.data === NOT_FOUND || err?.output?.statusCode === NOT_FOUND) throw new NoSuchThing('no such group');
      return null;
    }
  }

  return {
    async 'own-accounts'() {
      const me = socket() && self();
      return me?.accounts.length ? [{ id: me.accounts[0], name: me.name || null, accounts: me.accounts }] : null;
    },

    async rooms(query) {
      const found = await group(query);
      return found && [{ id: query.room, name: found.subject || null, server: null, category: null, threads: [] }];
    },

    /** All of them or null: she is in the group herself, so an empty or a short list is not whole. */
    async members(query) {
      const found = await group(query);
      const participants = found?.participants;
      if (!Array.isArray(participants) || !participants.length || found.size > participants.length) return null;
      const told = participants.map((one) => member(one, maps()));
      return told.includes(null) ? null : told;
    },

    /** WhatsApp shows who is online only to whoever follows them, which this bridge does not. */
    async activity() { return null; },
  };
}
