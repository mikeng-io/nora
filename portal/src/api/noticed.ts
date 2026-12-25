// Which reads Nora's change notices speak for, and whether notices are coming. The cache goes by it as well as the stream (./changes.ts).
import type { QueryKey } from "@tanstack/react-query";
import { store } from "../shell/store";

export const ROOMS = ["rooms"], FILES = ["files"], CLAIMS = ["claims"], LINES = ["portal-lines"];
/** Which reads a notice makes stale, by the contract and collection it names. */
export const READS: Record<string, string[][]> = {
  "graph/messages": [LINES],
  // A skill she learned goes with what it was learned from.
  "graph/holdings": [["graph"], CLAIMS, ["skills", "learned"]],
  "graph/threads": [["threads"], ["thread"], ["room-threads"], ["offer"], ["map", "events"]],
  "graph/drafts": [["draft"]],
  "files/documents": [["documents"]],
  "files/exports": [FILES],
  "files/attachments": [["attachments"]],
  "files/media": [["pictures"]],
  "files/references": [["references"]],
  "presence/positions": [["positions"]],
  "presence/places": [["map", "places"]],
  "management/accounts": [["accounts"]],
  "management/links": [["links"]],
  "management/proofs": [["proofs"]],
  "management/identities": [["people"], ["recognition"], ["choices"], ["rooms"], ["room-people"], ["room-threads"], ["managed", "standing"], ["managed", "holders"], ["managed", "keepers"], ["managed", "changes"]],
  "management/rooms": [["rooms"], ["room-people"], ["room-threads"]],
  "management/notified-devices": [["notified-devices"]],
  "management/statements": [["managed", "standing"]],
  "management/subjects": [["managed", "holders"], ["managed", "keepers"]],
  "management/changes": [["managed", "changes"]],
  "system/health": [["health"]],
  "music/lists": [["music"]],
  "music/songs": [["music-songs"], ["music-loudness"]],
};

/** Whether notices are coming. While they are not, what must not be missed is asked for at intervals. */
export const live = store(false);

/** Whether this page listens for them, so that what was missed while nobody looked is read again when they begin, and by nothing else besides. */
export const listening = store(false);

const ALL = Object.values(READS).flat();
/** Whether a notice tells when this read is no longer true. */
export const noticed = ({ queryKey }: { queryKey: QueryKey }) => ALL.some((key) => key.every((part, i) => queryKey[i] === part));
