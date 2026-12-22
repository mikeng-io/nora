import { useState } from "react";
import { demo, sampled } from "../api/demo";
import { proposed } from "../api/proposed";
import { t } from "../i18n";
import { ThemeSwitch } from "../shell/Frame";

/** What this device does: its look, its language and whether it is told when Nora writes. */
export function SettingsPage() {
  const [notify, setNotify] = useState(false);
  return (
    <div className="in wide">
      <div className="top">
        <div>
          <h1>{t("settings.title")}</h1>
          <p className="soft">{t("settings.lede")}</p>
        </div>
      </div>
      <div className="slim">
        <ul className="list">
          <li>
            <div className="li">
              <div><b>{t("settings.theme")}</b><div className="small soft">{t("settings.themeNote")}</div></div>
              <div style={{ flex: "none", width: 220 }}><ThemeSwitch /></div>
            </div>
          </li>
          <li>
            <div className="li">
              <div><b id="lang">{t("settings.language")}</b><div className="small soft">{t("settings.languageNote")}</div></div>
              <select className="input" style={{ width: 180, flex: "none" }} aria-labelledby="lang" defaultValue="en">
                <option value="en">English</option>
              </select>
            </div>
          </li>
          <li>
            <div className="li">
              <div><b id="notify">{t("settings.notify")}</b><div className="small soft">{t("settings.notifyNote")}</div></div>
              <button className="sw" role="switch" aria-checked={notify} aria-labelledby="notify" onClick={() => setNotify(!notify)} />
            </div>
          </li>
          <li>
            <div className="li"><div><b>{t("settings.motion")}</b><div className="small soft">{t("settings.motionNote")}</div></div></div>
          </li>
          <li>
            <div className="li">
              <div>
                <b>{t("settings.map")}</b>
                <div className="small soft"><a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer noopener">{t("settings.mapNote")}</a></div>
              </div>
            </div>
          </li>
        </ul>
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
  const row = (label: string, note: string, on: boolean, flip: () => void, id: string) => (
    <li>
      <div className="li">
        <div><b id={id}>{label}</b><div className="small soft">{note}</div></div>
        <button className="sw" role="switch" aria-checked={on} aria-labelledby={id} onClick={flip} />
      </div>
    </li>
  );
  return (
    <div className="blk">
      <h2>{t("sample.title")}</h2>
      <p className="small soft">{t("sample.lede")}</p>
      <ul className="list">
        <li>
          <div className="li">
            <div><b>{t("sample.theo")}</b><div className="small soft">{t("sample.theoNote")}</div></div>
            <button className="b sm" disabled={theo} onClick={() => (proposed.theoPicks(), setTheo(true))}>{theo ? t("sample.done") : t("sample.do")}</button>
          </div>
        </li>
        {row(t("sample.signal"), t("sample.signalNote"), lost, () => demo.signalLost.set(!lost), "s-sig")}
        {row(t("sample.location"), t("sample.locationNote"), down, () => demo.locationDown.set(!down), "s-loc")}
        {row(t("sample.offline"), t("sample.offlineNote"), offline, () => demo.offline.set(!offline), "s-off")}
      </ul>
    </div>
  );
}
