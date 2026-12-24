// Which units somebody was in when that was last read, by their ids alone. What is read of a unit can so be asked for beside the
// rooms and not after them. It decides nothing: Nora says as ever who may read a unit, and the rooms say which there are.
import { ownStorage } from "../conversation/unsent";

const KEPT = "units";
export const knownUnits = (): string[] => (ownStorage.getItem(KEPT) ?? "").split(" ").filter(Boolean);
export const keepUnits = (ids: string[]) => ownStorage.setItem(KEPT, ids.join(" "));
