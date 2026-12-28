// For tests: a sheet of styles as it is loaded, with all it imports in their places. A style that is imported in a test would be empty.
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";

export const sheet = (file: string): string => readFileSync(file, "utf8").replace(/^@import "(\.[^"]+)";$/gm, (_, next: string) => sheet(join(dirname(file), next)));
