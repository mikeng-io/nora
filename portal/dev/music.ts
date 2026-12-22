// Plays real songs to the Music page while its routes in Nora's API do not exist (../README.md «Music»):
// one list in memory, yt-dlp to find and fetch, ffmpeg to measure. It asks nobody who they are.
// Every step is logged with whether the screen of the device that asked was on.
import { execFile, spawn } from "node:child_process";
import { createReadStream, mkdtempSync, rmSync, statSync } from "node:fs";
import type { IncomingMessage, ServerResponse } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";
import type { Connect, Plugin } from "vite";
import { loudness, type Loudness } from "../src/music/levels.ts";
import { pick, silent, step, view, wantsMore, type Do, type Found } from "../src/music/queue.ts";

const run = promisify(execFile);
const [YT_DLP, ...YT_ARGS] = (process.env.YT_DLP ?? "yt-dlp").split(" ") as [string, ...string[]];
const HOSTS = ["youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"];
const TRACK = /^[\w-]{11}$/;
/** Longer than any song: a mix of hours would be fetched whole. */
const LONGEST = 15 * 60;
const WHO = { id: "person-you", name: "Ines" };
const PER_SECOND = 22_050;

type Entry = { id: string; title: string; channel?: string | null; uploader?: string | null; duration?: number | null };

async function listed(target: string, ...more: string[]): Promise<Found[]> {
  const { stdout } = await run(YT_DLP, [...YT_ARGS, "--no-warnings", "--flat-playlist", "-J", ...more, "--", target], { maxBuffer: 64e6, timeout: 25_000 });
  const answer = JSON.parse(stdout) as Entry & { entries?: Entry[] };
  return (answer.entries ?? [answer])
    .filter((e) => TRACK.test(e.id) && e.duration && e.duration <= LONGEST)
    .map((e) => ({ track: e.id, title: e.title, by: (e.channel ?? e.uploader ?? "").replace(/ - Topic$/, "") || null, seconds: e.duration! }));
}

/** The one song a link names, or null for words to search with. Any other address is refused. */
function linked(text: string): string | null | "refused" {
  if (!/^https?:\/\//i.test(text)) return null;
  const url = URL.canParse(text) ? new URL(text) : null;
  if (!url || !HOSTS.includes(url.hostname)) return "refused";
  const id = url.searchParams.get("v") ?? url.pathname.split("/").at(-1)!;
  return TRACK.test(id) ? id : "refused";
}

export function music(): Plugin {
  const folder = mkdtempSync(join(tmpdir(), "nora-music-"));
  process.once("exit", () => rmSync(folder, { recursive: true, force: true }));
  let held = silent(Date.now());
  const opened = Date.now();
  const say = (...words: unknown[]) => console.log(`music ${((Date.now() - opened) / 1000).toFixed(1).padStart(7)}s`, ...words);

  const files = new Map<string, Promise<string>>();
  const fetched = (track: string) => {
    let file = files.get(track);
    if (!file) {
      const path = join(folder, `${track}.m4a`);
      const fetch = () => run(YT_DLP, [...YT_ARGS, "--no-warnings", "--no-playlist", "-q", "-f", "bestaudio[ext=m4a]", "-o", path, "--", `https://www.youtube.com/watch?v=${track}`], { timeout: 120_000 });
      // YouTube now and then refuses an address it has just given out; asked again it gives another.
      file = fetch().catch(fetch).catch(fetch).then(() => (say("fetched", track), path));
      file.catch((e: Error) => { say("NOT FETCHED", track, e.message.split("\n").at(-2)); files.delete(track); });
      files.set(track, file);
    }
    return file;
  };
  const measured = new Map<string, Promise<Loudness>>();
  const measure = (track: string) => {
    let all = measured.get(track);
    if (!all) {
      all = fetched(track).then((path) => new Promise<Loudness>((done, failed) => {
        const parts: Buffer[] = [];
        const ffmpeg = spawn("ffmpeg", ["-v", "error", "-i", path, "-ac", "1", "-ar", `${PER_SECOND}`, "-f", "f32le", "-"], { stdio: ["ignore", "pipe", "inherit"] });
        ffmpeg.stdout.on("data", (b: Buffer) => parts.push(b));
        ffmpeg.on("error", failed);
        ffmpeg.on("close", (code) => {
          if (code) return failed(new Error("ffmpeg"));
          const raw = Buffer.concat(parts);
          done(loudness(new Float32Array(raw.buffer.slice(raw.byteOffset, raw.byteOffset + (raw.length & ~3))), PER_SECOND));
        });
      }));
      all.catch(() => measured.delete(track));
      measured.set(track, all);
    }
    return all;
  };

  /** What plays and what comes next are on this machine before a phone asks for them. */
  const ready = () => {
    for (const song of [held.now?.song, ...held.next.slice(0, 2)]) if (song) void measure(song.track).catch(() => {});
  };
  let looking = false;
  const fill = async () => {
    if (!wantsMore(held) || looking) return;
    looking = true;
    const { track } = held.now!.song;
    const had = [track, ...held.before.map((s) => s.track)];
    const like = await listed(`https://www.youtube.com/watch?v=${track}&list=RD${track}`, "-I", "2:20").catch(() => []);
    looking = false;
    const found = like.find((f) => !had.includes(f.track));
    if (found) { held = pick(held, found, crypto.randomUUID(), Date.now()); say("picked", found.title); ready(); }
  };

  const json = (res: ServerResponse, body: unknown, status = 200) => {
    res.writeHead(status, { "Content-Type": "application/json", "Cache-Control": "no-store" }).end(JSON.stringify(body));
  };
  const body = async (req: IncomingMessage) => {
    let text = "";
    for await (const part of req) if ((text += part).length > 10_000) throw new Error("too long");
    return JSON.parse(text) as Do;
  };

  const answer = async (req: IncomingMessage, res: ServerResponse) => {
    const url = new URL(req.url!, "http://here");
    const [, what, track = ""] = url.pathname.split("/");
    if (what === "state" && req.method === "POST") {
      const d = await body(req);
      if (d.do === "add" && !(TRACK.test(d.found.track) && d.found.seconds <= LONGEST)) return say("REFUSED", JSON.stringify(d.found)), json(res, {}, 400);
      const was = held;
      held = step(held, d, WHO, Date.now());
      const screen = url.searchParams.get("screen");
      if (d.do === "heard") say("heard", `${d.at.toFixed(1)}s`, `screen ${screen}`);
      else say(held === was ? "(nothing)" : "->", d.do, `screen ${screen}`, ...(d.do === "play_here" ? [url.searchParams.get("page")] : []), "| now:", held.now?.song.title ?? "nothing", "| next:", held.next[0]?.title ?? "nothing");
      ready();
      void fill();
      return json(res, view(held, Date.now()));
    }
    if (what === "state") return json(res, view(held, Date.now()));
    if (what === "find") {
      const text = (url.searchParams.get("q") ?? "").trim().slice(0, 200);
      const id = linked(text);
      if (id === "refused" || !text) return say("looked for", JSON.stringify(text), "not a song's address"), json(res, []);
      // Asked for more than are shown, because mixes of hours are left out.
      const songs = (await listed(id ? `https://www.youtube.com/watch?v=${id}` : `ytsearch20:${text}`)).slice(0, 8);
      say("looked for", JSON.stringify(text), songs.length, "found");
      return json(res, songs);
    }
    if (!TRACK.test(track)) return json(res, {}, 404);
    if (what === "levels") {
      const { levels, from, to } = await measure(track);
      return void res.writeHead(200, { "Content-Type": "application/octet-stream", "X-Heard": `${from} ${to}` }).end(levels);
    }
    if (what !== "audio") return json(res, {}, 404);
    // Tried three times: then it cannot be had, which is all that lets a device pass it over.
    const path = await fetched(track).catch(() => null);
    if (!path) return json(res, {}, 404);
    const { size } = statSync(path);
    // An iPhone plays nothing that cannot be asked for in parts.
    const asked = /^bytes=(\d+)-(\d*)$/.exec(req.headers.range ?? "");
    const from = asked ? Number(asked[1]) : 0, to = asked?.[2] ? Math.min(Number(asked[2]), size - 1) : size - 1;
    if (from > to) return void res.writeHead(416, { "Content-Range": `bytes */${size}` }).end();
    res.writeHead(asked ? 206 : 200, {
      "Content-Type": "audio/mp4", "Accept-Ranges": "bytes", "Content-Length": to - from + 1,
      ...(asked && { "Content-Range": `bytes ${from}-${to}/${size}` }),
    });
    say("sound", req.method, track, req.headers.range ?? "whole");
    createReadStream(path, { start: from, end: to }).pipe(res);
  };
  const use = ({ middlewares }: { middlewares: Connect.Server }) => void middlewares.use("/dev/music", (req, res) => {
    answer(req, res).catch((e: Error) => { say("FAILED", req.url, e.message.split("\n")[0]); if (!res.headersSent) json(res, {}, 502); });
  });
  return { name: "nora-music", configureServer: use, configurePreviewServer: use };
}
