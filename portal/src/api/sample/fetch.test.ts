import { expect, test } from "vitest";
import contract from "../../../contract/v1.json";
import { routes } from "./fetch";

test("the sample answers only routes that Nora has, by the names she gives them", () => {
  const hers = Object.entries(contract.paths).flatMap(([path, ways]) => Object.keys(ways).map((way) => [way.toUpperCase(), path.replace(/\{[^}]+\}/g, "x")] as const));
  const unknown = routes.filter(([way, path]) => !hers.some(([w, p]) => w === way && path.test(p)));
  expect(unknown.map(([way, path]) => `${way} ${path}`)).toEqual([]);
});
