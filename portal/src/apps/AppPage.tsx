import { useQuery } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { useRef } from "react";
import { q } from "../api/queries";
import { t } from "../i18n";
import { NoPage } from "../shell/Lost";
import { Waiting } from "../shell/states";
import { useOwnName } from "../shell/tab";
import { ReadNotice } from "../threads/ReadNotice";
import { useApps } from "./apps";

/** What an app may do here: run, keep what is its own, use forms, hold the pointer and open a tab. Not among it is leading the portal anywhere else. */
const MAY = "allow-scripts allow-same-origin allow-forms allow-pointer-lock allow-popups allow-popups-to-escape-sandbox";
/** What of the device it may use: the whole screen, sound that starts, copying and sharing something, and keeping the screen on. It cannot read what was copied. */
const USES = "fullscreen; autoplay; clipboard-write; web-share; screen-wake-lock";

/** An app, running from its own address inside the portal under the name the installation gives it. A frame does not tell whether anything came up in it, so
    the way to the app's own page is always there. */
export function AppPage({ id }: { id: string }) {
  const { data, error } = useQuery(q.installation), app = useApps().find((a) => a.id === id);
  const frame = useRef<HTMLIFrameElement>(null);
  useOwnName(app?.name);
  if (data && !app) return <NoPage />;
  if (!app) return <div className="in"><h1>{t("read.app")}</h1>{error ? <ReadNotice error={error} what={t("read.app")} /> : <Waiting what={t("read.app")} />}</div>;
  /** It has the keyboard as it opens, unless somebody has turned to something else on the page by then. */
  const opened = () => { if (document.activeElement === document.body || document.activeElement?.matches("main, main h1")) frame.current?.focus({ preventScroll: true }); };
  return (
    <div className="appw">
      <header>
        <h1>{app.name}</h1>
        <a className="b sm q" href={app.url}>{t("app.alone")}<ExternalLink className="i" aria-hidden="true" /></a>
      </header>
      <iframe ref={frame} title={app.name} src={app.url} sandbox={MAY} allow={USES} onLoad={opened} />
    </div>
  );
}
