import { Bell, Languages, Map as MapIcon, MapPinOff, RadioTower, SunMoon, Utensils, WifiOff, Wind } from "lucide-react";
import { useState, type ReactNode } from "react";
import { demo, sampled } from "../api/demo";
import { proposed } from "../api/proposed";
import { t } from "../i18n";
import { ThemeSwitch } from "../shell/Frame";
import { Pane, Row } from "../shell/panes";
import { Select } from "../shell/Select";
import { moving, setMoving } from "../thread/pace";

/** What this device does: its look, its language and whether it is told when Nora writes. */
export function SettingsPage() {
  const [notify, setNotify] = useState(false);
  const drifts = moving.use();
  return (
    <div className="in wide">
      <div className="top">
        <div>
          <h1>{t("settings.title")}</h1>
          <p className="soft">{t("settings.lede")}</p>
        </div>
      </div>
      <div className="panes one">
        <Pane>
          <Row mark={<SunMoon className="i" aria-hidden="true" />} name={t("settings.theme")} line={t("settings.themeNote")}><ThemeSwitch /></Row>
          <Row mark={<Languages className="i" aria-hidden="true" />} id="lang" name={t("settings.language")} line={t("settings.languageNote")}>
            <Select aria-labelledby="lang" defaultValue="en"><option value="en">English</option></Select>
          </Row>
          <Row mark={<Bell className="i" aria-hidden="true" />} id="notify" name={t("settings.notify")} line={t("settings.notifyNote")}>
            <button className="sw" role="switch" aria-checked={notify} aria-labelledby="notify" onClick={() => setNotify(!notify)} />
          </Row>
          <Row mark={<Wind className="i" aria-hidden="true" />} id="moving" name={t("settings.motion")} line={t("settings.motionNote")}>
            <button className="sw" role="switch" aria-checked={drifts} aria-labelledby="moving" onClick={() => setMoving(!drifts)} />
          </Row>
          <Row
            mark={<MapIcon className="i" aria-hidden="true" />} name={t("settings.map")}
            line={<a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer noopener">{t("settings.mapNote")}</a>}
          />
        </Pane>
        {sampled && <SampleControls />}
      </div>
    </div>
  );
}

/** Switches for the sample data, so each state a screen must handle can be seen. */
function SampleControls() {
  const lost = demo.signalLost.use();
  const down = demo.locationDown.use();
  const offline = demo.offline.use();
  const [theo, setTheo] = useState(false);
  const flip = (mark: ReactNode, name: string, line: string, on: boolean, turn: () => void, id: string) => (
    <Row mark={mark} id={id} name={name} line={line}>
      <button className="sw" role="switch" aria-checked={on} aria-labelledby={id} onClick={turn} />
    </Row>
  );
  return (
    <Pane title={t("sample.title")} note={t("sample.lede")}>
      <Row mark={<Utensils className="i" aria-hidden="true" />} name={t("sample.theo")} line={t("sample.theoNote")}>
        <button className="b sm" disabled={theo} onClick={() => (proposed.theoPicks(), setTheo(true))}>{theo ? t("sample.done") : t("sample.do")}</button>
      </Row>
      {flip(<RadioTower className="i" aria-hidden="true" />, t("sample.signal"), t("sample.signalNote"), lost, () => demo.signalLost.set(!lost), "s-sig")}
      {flip(<MapPinOff className="i" aria-hidden="true" />, t("sample.location"), t("sample.locationNote"), down, () => demo.locationDown.set(!down), "s-loc")}
      {flip(<WifiOff className="i" aria-hidden="true" />, t("sample.offline"), t("sample.offlineNote"), offline, () => demo.offline.set(!offline), "s-off")}
    </Pane>
  );
}
