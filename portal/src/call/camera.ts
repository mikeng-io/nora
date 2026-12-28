// The camera of a call. It is asked for when somebody presses for it, one picture a second is sent while it is on and looked at,
// and it is let go of as soon as it is off.
import { LONGEST_PICTURE, type FromPage } from "./messages";

const LONGER = 768, EVERY = 1_000;
/** A picture's size with its longer side at most as Nora takes it; a small one stays as it is. */
export function fitted(width: number, height: number): [number, number] {
  const k = Math.min(1, LONGER / Math.max(width, height));
  return [Math.round(width * k), Math.round(height * k)];
}

export type Camera = ReturnType<typeof camera>;
/** `ready` says whether a picture may go now. `changed` is told whenever it goes on, turns round or goes off, also by itself. */
export function camera(ready: () => boolean, send: (message: FromPage) => void, changed: (now: { view: HTMLVideoElement; back: boolean; turns: boolean } | null) => void) {
  // The one that is shown is the one that is sent from, so nothing goes that its person could not see.
  const view = document.createElement("video"), paper = document.createElement("canvas");
  view.muted = view.playsInline = true;
  let stream: MediaStream | null = null, timer: ReturnType<typeof setInterval> | undefined, asked = 0, told = false;

  const picture = () => {
    const track = stream?.getVideoTracks()[0];
    // Nobody sees that it sends while the page is away, so it does not.
    if (!track || track.muted || document.hidden || !view.videoWidth || !ready()) return;
    [paper.width, paper.height] = fitted(view.videoWidth, view.videoHeight);
    paper.getContext("2d")!.drawImage(view, 0, 0, paper.width, paper.height);
    const jpeg = [0.75, 0.5, 0.3].map((fine) => () => paper.toDataURL("image/jpeg", fine).split(",")[1]!);
    for (const make of jpeg) {
      const made = make();
      if (made.length < 4 || made.length > LONGEST_PICTURE) continue;
      told = true;
      return send({ type: "picture", jpeg: made });
    }
  };
  /** Says that it went off, once and only where she was shown something. */
  const dark = () => { if (told) send({ type: "camera_off" }); told = false; };
  const letGo = () => {
    clearInterval(timer);
    stream?.getTracks().forEach((t) => { t.onended = null; t.stop(); });
    stream = null;
    view.srcObject = null;
  };
  const off = () => {
    asked++;
    const was = stream;
    letGo();
    dark();
    if (was) changed(null);
  };
  const away = () => { if (document.hidden) dark(); };
  document.addEventListener("visibilitychange", away);

  return {
    /** Throws what the browser throws where it gives no camera; then it is off. */
    async on(back = false) {
      const mine = ++asked;
      // A phone gives one camera at a time. Who the one showed is not who the other shows.
      letGo();
      dark();
      let got: MediaStream;
      try {
        got = await navigator.mediaDevices.getUserMedia({ video: { facingMode: back ? "environment" : "user", width: { ideal: 1_280 } } });
      } catch (e) {
        if (mine === asked) { dark(); changed(null); }
        throw e;
      }
      if (mine !== asked) return got.getTracks().forEach((t) => t.stop());
      stream = got;
      const track = got.getVideoTracks()[0]!, faces = track.getSettings().facingMode;
      track.onended = off;
      // Only a phone says which way a camera looks; two on a desk are not a front and a back.
      const many = faces ? (await navigator.mediaDevices.enumerateDevices().catch(() => [])).filter((d) => d.kind === "videoinput").length : 1;
      if (mine !== asked) return;
      view.srcObject = got;
      await view.play().catch(() => {});
      if (mine !== asked) return;
      changed({ view, back: faces ? faces === "environment" : back, turns: many > 1 });
      picture();
      timer = setInterval(picture, EVERY);
    },
    off,
    end() { off(); document.removeEventListener("visibilitychange", away); },
  };
}
