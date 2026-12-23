import { session } from "../shell/session";
import { store } from "../shell/store";

/** What is looked for among the documents, kept while a result is opened and only for whoever typed it. It never goes into an address. */
export const sought = store("");
let { person } = session.get();
session.subscribe(() => {
  if (session.get().person === person) return;
  ({ person } = session.get());
  sought.set("");
});
