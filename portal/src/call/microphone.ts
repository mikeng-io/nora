// The microphone of a call: heard at the device's own rate, sent at Nora's.
import { SIZE } from "./her/ear";
import tap from "./tap.js?url&no-inline";

/** Asked for inside the press itself, for only then does a phone let sound begin. */
export const askForMicrophone = () => navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });

export type Microphone = Awaited<ReturnType<typeof microphone>>;
/** `lost`: the device was taken away, or another app has it for good. */
export async function microphone(ctx: AudioContext, stream: MediaStream, send: (sound: ArrayBuffer) => void, lost: () => void) {
  const track = stream.getAudioTracks()[0]!;
  await ctx.audioWorklet.addModule(tap);
  const from = ctx.createMediaStreamSource(stream), level = ctx.createAnalyser(), taps = new AudioWorkletNode(ctx, "tap"), quiet = ctx.createGain();
  level.fftSize = SIZE;
  // Safari runs only what leads to an output, so it ends in one that is silent.
  quiet.gain.value = 0;
  from.connect(level).connect(taps).connect(quiet).connect(ctx.destination);
  taps.port.onmessage = ({ data }: MessageEvent<ArrayBuffer>) => { if (track.enabled) send(data); };
  track.addEventListener("ended", lost);
  return {
    level,
    turn(on: boolean) { track.enabled = on; },
    stop() {
      track.removeEventListener("ended", lost);
      taps.port.onmessage = null;
      stream.getTracks().forEach((t) => t.stop());
      from.disconnect();
      taps.disconnect();
    },
  };
}
