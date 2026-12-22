import { describe, expect, it } from "vitest";
import { passive } from "./mermaid";

const svg = (inside: string) => `<svg xmlns="http://www.w3.org/2000/svg">${inside}</svg>`;

describe("a drawing put on the page", () => {
  it.each([
    ["a script", "<script>1</script>"],
    ["a picture from elsewhere", '<image href="https://evil.example/i.png"/>'],
    ["a link", '<a href="https://evil.example"><text>x</text></a>'],
    ["HTML inside it", "<foreignObject><div/></foreignObject>"],
    ["a handler", '<g onclick="x()"/>'],
    ["a style that loads", "<style>g{fill:url(https://evil.example/f)}</style>"],
    ["an imported style", '<style>@import "https://evil.example/f";</style>'],
    ["a picture chosen by size", "<style>g{fill:image-set('https://evil.example/i' 1x)}</style>"],
    ["an escaped word in a style", "<style>g{fill:u\\72l(https://evil.example/f)}</style>"],
    ["an escaped word in an attribute", '<g fill="u\\72l(https://evil.example/f)"/>'],
    ["a style spelled in character codes", "<style>&#64;import 'https://evil.example/f'; g{fill:&#117;rl(https://evil.example/f)}</style>"],
    ["an attribute spelled in character codes", '<g fill="&#117;rl(https://evil.example/f)"/>'],
    ["an HTML picture", '<img xmlns="http://www.w3.org/1999/xhtml" src="https://evil.example/i.png"/>'],
    ["an element that only looks like a drawing", '<form action="https://evil.example"/>'],
    ["a reference outside itself", '<use href="https://evil.example/f#a"/>'],
  ])("is refused with %s", (_, inside) => expect(passive(svg(inside))).toBeNull());

  it("may point at its own parts", () => {
    const own = svg('<marker id="a"/><path marker-end="url(#a)"/><use href="#a"/>');
    expect(passive(own)?.outerHTML).toBe(own);
  });
});
