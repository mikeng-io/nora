// Generated Chromium actuator; pytest owns assertions and disposable services.
// Commands and responses use JSON lines; every timeout_ms value is milliseconds.

import { createInterface } from "node:readline";
import { chromium } from "playwright-core";

const CAP = 200_000;

const browser = await chromium.launch({
  headless: true,
  executablePath: process.env.NORA_CHROMIUM_PATH || undefined,
});

const contexts = new Map();

function write(id, payload) {
  process.stdout.write(`${JSON.stringify({ id, ...payload })}\n`);
}

function fail(id, error) {
  write(id, { ok: false, error: String(error?.message ?? error) });
}

async function open(name, headers, noSw) {
  if (contexts.has(name)) throw new Error(`context ${name} already open`);
  const context = await browser.newContext({
    extraHTTPHeaders: headers ?? {},
    viewport: { width: 1280, height: 900 },
    ...(noSw ? { serviceWorkers: "block" } : {}),
  });
  const page = await context.newPage();
  const entry = { context, page, responses: [], errors: [], armed: new Map() };
  page.on("pageerror", (e) => entry.errors.push(`pageerror: ${e.message}`));
  page.on("console", (m) => {
    if (m.type() === "error" && !/GL Driver Message|WebGL/.test(m.text())) {
      entry.errors.push(`console: ${m.text()}`);
    }
  });
  context.on("response", async (res) => {
    try {
      const headers = res.headers();
      const record = { url: res.url(), status: res.status(),
        method: res.request().method(), body: "" };
      entry.responses.push(record);
      if (headers["x-action-redirect"]) record.actionRedirect = headers["x-action-redirect"];
      if (headers.location) record.location = headers.location;
      const type = headers["content-type"] ?? "";
      // json for API evidence; x-component/text/plain carry the server-action
      // result or redirect payload the client acted on.
      if (type.includes("json") || type.includes("x-component")
          || type.includes("text/plain")) {
        record.bodyPromise = res.text().then((body) => {
          record.body = body.length > CAP ? body.slice(0, CAP) : body;
          delete record.bodyPromise;
          return record.body;
        });
        await record.bodyPromise;
      }
    } catch {
      // A raced/closed target's unreadable body is not evidence either way.
    }
  });
  contexts.set(name, entry);
}


function responseMatch(response, command) {
  const url = typeof response.url === "string" ? response.url : response.url();
  const method = response.request ? response.request().method() : response.method;
  if (command.method && method !== command.method) return false;
  if (command.path) return new URL(url).pathname === command.path;
  return url.includes(command.url_part);
}

function responseKey(command) {
  return `${command.method ?? ""}:${command.path ?? command.url_part ?? ""}`;
}

async function responsePayload(entry, response) {
  const body = await response.text();
  return { status: response.status(), url: response.url(),
    body: body.length > CAP ? body.slice(0, CAP) : body };
}

function ctx(name) {
  const entry = contexts.get(name);
  if (!entry) throw new Error(`no context named ${name}`);
  return entry;
}

const handlers = {
  new: async (c) => {
    await open(c.name, c.headers, c.noSw);
    return {};
  },
  goto: async (c) => {
    const res = await ctx(c.name).page.goto(c.url, {
      waitUntil: "domcontentloaded",
      timeout: c.timeout_ms ?? 60_000,
    });
    return { status: res?.status() ?? null, url: ctx(c.name).page.url(),
      title: await ctx(c.name).page.title() };
  },
  fill: async (c) => {
    await ctx(c.name).page.getByLabel(c.label).fill(c.value);
    return {};
  },
  click_text: async (c) => {
    await ctx(c.name).page.getByText(c.text, { exact: c.exact ?? true }).first().click();
    return {};
  },
  click_role: async (c) => {
    await ctx(c.name).page.getByRole(c.role, { name: c.text, exact: c.exact ?? true }).click();
    return {};
  },
  wait_url: async (c) => {
    try {
      // "commit" resolves on client-side router navigations too; the default
      // "load" never fires for a pushState switch like the post-sign-in redirect.
      await ctx(c.name).page.waitForURL(new RegExp(c.regex), {
        waitUntil: "commit",
        timeout: c.timeout_ms ?? 30_000,
      });
      return { matched: true, url: ctx(c.name).page.url() };
    } catch {
      return { matched: false, url: ctx(c.name).page.url() };
    }
  },
  wait_text: async (c) => {
    try {
      // filter() narrows the matched set itself; a hidden live-region copy of
      // the same string must not shadow the rendered one.
      await ctx(c.name).page.getByText(c.text, { exact: false })
        .filter({ visible: true }).first()
        .waitFor({ state: "visible", timeout: c.timeout_ms ?? 30_000 });
      return { visible: true };
    } catch {
      return { visible: false };
    }
  },
  visible: async (c) => {
    const loc = ctx(c.name).page.getByText(c.text, { exact: c.exact ?? false })
      .filter({ visible: true }).first();
    return { visible: await loc.isVisible().catch(() => false) };
  },
  arm_response: async (c) => {
    const entry = ctx(c.name);
    const waiting = entry.page.waitForResponse(
      (r) => responseMatch(r, c), { timeout: c.timeout_ms ?? 30_000 })
      .then((res) => responsePayload(entry, res))
      .catch(() => ({ status: null, url: null,
        errors: entry.errors,
        responses: entry.responses.slice(-20).map((r) => ({
          url: r.url, status: r.status, method: r.method })) }));
    entry.armed.set(responseKey(c), waiting);
    return {};
  },
  wait_response: async (c) => {
    const entry = ctx(c.name);
    const key = responseKey(c);
    if (entry.armed.has(key)) {
      const armed = entry.armed.get(key);
      entry.armed.delete(key);
      return armed;
    }
    const seen = entry.responses.find((r) => responseMatch(r, c));
    if (seen) return { status: seen.status, url: seen.url,
      body: seen.bodyPromise ? await seen.bodyPromise.catch(() => "") : seen.body ?? "" };
    try {
      const res = await entry.page.waitForResponse(
        (r) => responseMatch(r, c), { timeout: c.timeout_ms ?? 30_000 });
      return { status: res.status(), url: res.url(), body: await res.text() };
    } catch {
      return { status: null, url: null,
        errors: entry.errors,
        responses: entry.responses.slice(-20).map((r) => ({
          url: r.url, status: r.status, method: r.method })) };
    }
  },
  render_settled: async (c) => {
    await ctx(c.name).page.evaluate(() => new Promise((resolve) => {
      requestAnimationFrame(() => requestAnimationFrame(resolve));
    }));
    return {};
  },
  url: async (c) => ({ url: ctx(c.name).page.url() }),
  eval: async (c) => ({
    value: await ctx(c.name).page.evaluate(c.expression).catch((e) => `ERR ${e}`),
  }),
  html: async (c) => ({ html: await ctx(c.name).page.content() }),
  api: async (c) => {
    const res = await ctx(c.name).context.request.fetch(c.url, {
      method: c.method ?? "GET",
      data: c.body,
      headers: c.headers,
      timeout: c.timeout_ms ?? 30_000,
    });
    return { status: res.status(), body: await res.text() };
  },
  cookies: async (c) => ({
    cookies: (await ctx(c.name).context.cookies())
      .map(({ name, domain, path }) => ({ name, domain, path })),
  }),
  responses: async (c) => ({ responses: ctx(c.name).responses }),
  clear_responses: async (c) => {
    ctx(c.name).responses.length = 0;
    return {};
  },
  pageerrors: async (c) => ({ errors: ctx(c.name).errors }),
  screenshot: async (c) => {
    await ctx(c.name).page.screenshot({ path: c.path, fullPage: true });
    return {};
  },
  shutdown: async () => {
    setTimeout(() => process.exit(0), 50);
    return {};
  },
};

write(null, { ok: true, ready: true });

// Commands run strictly in arrival order: a later step (click, goto) depends
// on earlier state (the context being open, the page having navigated).
let chain = Promise.resolve();
createInterface({ input: process.stdin }).on("line", (line) => {
  chain = chain.then(async () => {
    let cmd;
    try {
      cmd = JSON.parse(line);
    } catch {
      return fail(null, "unparsable command line");
    }
    const handler = handlers[cmd.cmd];
    if (!handler) return fail(cmd.id, `unknown command ${cmd.cmd}`);
    try {
      write(cmd.id, { ok: true, result: await handler(cmd) });
    } catch (error) {
      fail(cmd.id, error);
    }
  });
});
