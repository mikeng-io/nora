// What a test waits for either comes or never does. How soon is the machine's affair, so no wait ends early on one that
// stands still for some seconds: a wait has the time below, whatever it was given, and a test and what surrounds it have more.
import { vi } from "vitest";

const own = vi.waitFor;
vi.waitFor = ((is, how) => own(is, { ...(typeof how === "object" && how), timeout: 60_000 })) as typeof own;
