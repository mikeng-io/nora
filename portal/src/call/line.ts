// The open line of a call. The sample plays one of its own in its place (./sample.ts).
import { parsed, type FromPage, type ToPage } from "./messages";

export type Line = {
  send: (what: ArrayBuffer | FromPage) => void;
  /** How many bytes still wait to leave this device. */
  waiting: () => number;
  close: () => void;
};
/** What comes on it. `lost`: it broke, or never came about; nothing follows. */
export type Listener = { message: (message: ToPage) => void; sound: (sound: ArrayBuffer) => void; lost: () => void };

/** Left out of a build that asks Nora, as in api/panel.ts. */
const sample = import.meta.env.VITE_NORA_DATA === "api" ? null : () => import("./sample");

export async function openLine(to: Listener): Promise<Line> {
  if (sample) return (await sample()).sampleLine(to);
  const socket = new WebSocket(`${location.origin.replace(/^http/, "ws")}/v1/voice/calls`);
  socket.binaryType = "arraybuffer";
  socket.onmessage = ({ data }: MessageEvent<string | ArrayBuffer>) => {
    if (typeof data !== "string") return to.sound(data);
    const message = parsed(data);
    if (message) to.message(message);
  };
  socket.onclose = () => to.lost();
  return {
    send: (what) => { if (socket.readyState === WebSocket.OPEN) socket.send(what instanceof ArrayBuffer ? what : JSON.stringify(what)); },
    waiting: () => socket.bufferedAmount,
    close: () => { socket.onclose = socket.onmessage = null; socket.close(); },
  };
}
