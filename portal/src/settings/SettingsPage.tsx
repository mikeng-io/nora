import { useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Braces, FastForward, Hourglass, Images, Languages, LogOut, Map as MapIcon, MapPinOff, Milestone, Moon, RadioTower, SlidersHorizontal, SunMoon, UsersRound, Utensils, WifiOff, Wind } from "lucide-react";
import { cn } from "cn";
import { useState, type ReactNode } from "react";
import { flushSync } from "react-dom";
import { ANSWERS, demo, NEXT, sampled } from "../api/demo";
import { proposed } from "../api/proposed";
import { LegalLinks } from "../gate/Legal";
import { language, LANGUAGES, learn, setLanguage, t, type Language } from "../i18n";
import { NightSwitch, ThemeSwitch } from "../shell/Schemes";
import { Pane, Row } from "../shell/panes";
import { Select } from "../shell/Select";
import { moving, setMoving } from "../thread/pace";
import { Notify } from "./Notify";
import { Button, buttonVariants } from "@portal/ui/button";
import { Switch } from "@portal/ui/switch";

/** A link that looks like the set's button. By `cn`, or the border of every button, which is none, would win over this one's. */
const LINK = cn(buttonVariants({ variant: "outline", size: "sm" }));

/** The page is said anew once the words are here, all at once, and the hand stays on the choice. */
async function speak(next: Language) {
  await learn(next);
  const change = () => {
    flushSync(() => setLanguage(next));
    document.getElementById("language")?.focus();
  };
  if (document.startViewTransition) document.startViewTransition(change);
  else change();
}

/** What this device does: its look, its language and whether it is told when Nora writes. */
export function SettingsPage() {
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
          <Row mark={<Moon className="i" aria-hidden="true" />} name={t("settings.night")} line={t("settings.nightNote")}><NightSwitch /></Row>
          <Row mark={<Languages className="i" aria-hidden="true" />} id="lang" name={t("settings.language")} line={t("settings.languageNote")}>
            <Select id="language" aria-labelledby="lang" value={language.get()} onChange={(e) => void speak(e.target.value as Language)}>
              {Object.entries(LANGUAGES).map(([tag, name]) => <option key={tag} value={tag} lang={tag}>{name}</option>)}
            </Select>
          </Row>
          <Notify />
          <Row mark={<Wind className="i" aria-hidden="true" />} id="moving" name={t("settings.motion")} line={t("settings.motionNote")}>
            <Switch nativeButton render={<button type="button" />} aria-labelledby="moving" checked={drifts} onCheckedChange={setMoving} />
          </Row>
          <Row
            mark={<MapIcon className="i" aria-hidden="true" />} name={t("settings.map")}
            line={<><a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer noopener">{t("settings.mapNote")}</a><br />{t("event.placeData")}</>}
          />
          <Row mark={<LogOut className="i" aria-hidden="true" />} name={t("settings.leave")} line={t("settings.leaveNote")}>
            <Link to="/you" search={{ view: "control" }} data-slot="button" className={LINK}>{t("settings.toYou")}</Link>
          </Row>
          {/* Its reader is large, so it is not asked for before somebody goes there. */}
          <Row mark={<Braces className="i" aria-hidden="true" />} name={t("api.title")} line={t("settings.apiNote")}>
            <Link to="/api" preload={false} data-slot="button" className={LINK}>{t("settings.toApi")}</Link>
          </Row>
        </Pane>
        {sampled && <SampleControls />}
      </div>
      <LegalLinks />
    </div>
  );
}

/** The words of the switch for the control panel, which the build that asks Nora has not. */
const AFTER = {
  en: ["The next change in the control panel", "What happens to it once, for example when a setting is saved.", "It is done", "Somebody else is first", "Nora takes her time", "Nora never takes it"],
  "zh-Hant-HK": ["控制台的下一個變更", "只影響一次，例如儲存設定時。", "順利完成", "有人搶先更改", "Nora 需要一點時間", "Nora 一直沒有處理"],
  "zh-Hans": ["控制台的下一个变更", "只影响一次，例如保存设置时。", "顺利完成", "有人抢先更改", "Nora 需要一点时间", "Nora 一直没有处理"],
} satisfies Record<Language, string[]>;
/** The words of the switch for the first release, which the build that asks Nora has not. */
const FIRST: Record<Language, [string, string]> = {
  en: ["Only what the first release has", "The control panel as a real Nora serves it first."], "zh-Hant-HK": ["只顯示首個版本的內容", "控制台最初能從真正的 Nora 取得的內容。"], "zh-Hans": ["只显示首个版本的内容", "控制台最初能从真正的 Nora 取得的内容。"],
};
/** Switches for the sample data, so each state a screen must handle can be seen. */
function SampleControls() {
  const lost = demo.signalLost.use();
  const down = demo.locationDown.use();
  const offline = demo.offline.use();
  const manages = demo.manages.use(), oneGroup = demo.oneGroup.use();
  const copies = demo.copies.use(), first = demo.first.use(), [only, about] = FIRST[language.use()];
  const next = demo.next.use(), [after, note, ...befalls] = AFTER[language.use()];
  const answers = demo.answers.use(), client = useQueryClient();
  const [theo, setTheo] = useState(false);
  const flip = (mark: ReactNode, name: string, line: string, on: boolean, turn: () => void, id: string) => (
    <Row mark={mark} id={id} name={name} line={line}>
      <Switch nativeButton render={<button type="button" />} aria-labelledby={id} checked={on} onCheckedChange={turn} />
    </Row>
  );
  return (
    <Pane title={t("sample.title")} note={t("sample.lede")}>
      <Row mark={<Utensils className="i" aria-hidden="true" />} name={t("sample.theo")} line={t("sample.theoNote")}>
        <Button variant="outline" size="sm" disabled={theo} onClick={() => (proposed.theoPicks(), setTheo(true))}>{theo ? t("sample.done") : t("sample.do")}</Button>
      </Row>
      {flip(<RadioTower className="i" aria-hidden="true" />, t("sample.signal"), t("sample.signalNote"), lost, () => demo.signalLost.set(!lost), "s-sig")}
      {flip(<MapPinOff className="i" aria-hidden="true" />, t("sample.location"), t("sample.locationNote"), down, () => demo.locationDown.set(!down), "s-loc")}
      {flip(<SlidersHorizontal className="i" aria-hidden="true" />, t("sample.manages"), t("sample.managesNote"), manages, () => demo.manages.set(!manages), "s-man")}
      {manages && flip(<UsersRound className="i" aria-hidden="true" />, t("sample.oneGroup"), t("sample.oneGroupNote"), oneGroup, () => demo.oneGroup.set(!oneGroup), "s-one")}
      {flip(<Images className="i" aria-hidden="true" />, t("sample.copies"), t("sample.copiesNote"), copies, () => demo.copies.set(!copies), "s-cop")}
      {manages && flip(<Milestone className="i" aria-hidden="true" />, only, about, first, () => { demo.first.set(!first); void client.resetQueries(); }, "s-first")}
      <Row mark={<Hourglass className="i" aria-hidden="true" />} id="s-ans" name={t("sample.answers")} line={t("sample.answersNote")}>
        <Select aria-labelledby="s-ans" value={answers} onChange={(e) => { demo.answers.set(ANSWERS.find((a) => a === e.target.value)!); void client.resetQueries(); }}>
          {ANSWERS.map((a) => <option key={a} value={a}>{t(`sample.answers.${a}`)}</option>)}
        </Select>
      </Row>
      {manages && (
        <Row mark={<FastForward className="i" aria-hidden="true" />} id="s-next" name={after!} line={note}>
          <Select aria-labelledby="s-next" value={next} onChange={(e) => demo.next.set(NEXT.find((n) => n === e.target.value)!)}>{NEXT.map((n, i) => <option key={n} value={n}>{befalls[i]}</option>)}</Select>
        </Row>
      )}
      {flip(<WifiOff className="i" aria-hidden="true" />, t("sample.offline"), t("sample.offlineNote"), offline, () => demo.offline.set(!offline), "s-off")}
    </Pane>
  );
}
