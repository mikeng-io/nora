import { speaker } from "../i18n";

// What the page of Health says and the control panel with it, loaded with either of them. What the menu says of her as well is in the words of every page.
const en = {
  "is.works": "Works", "is.slow": "Slow", "is.needs_you": "Needs you", "is.down": "Down", "is.off": "Off", "is.unchecked": "Not checked",
  "for": "{is} for {time}", "for.needs_you": "{is}, down for {time}",
  "work": "{count} of {all} parts work", "work.full": "{count} of {all} parts work.",
  "again": "Connect again", "newKey": "Give a new key", "giveKey": "Give a key", "goOn": "Go on with the key", "finish": "Finish connecting",
  // For whoever has that beside it. To everybody else it is said that whoever runs Nora has to.
  "yours.signed_out": "Its account was signed out. Connect it again to have it back.", "yours.refused": "It no longer accepts her key. With a new one it works again.",
};
type Said = Record<keyof typeof en, string>;
const hant: Said = {
  "is.works": "正常", "is.slow": "緩慢", "is.needs_you": "需要你處理", "is.down": "停了", "is.off": "關閉", "is.unchecked": "未檢查",
  "for": "{is}，已有 {time}", "for.needs_you": "{is}，停了 {time}",
  "work": "{all} 個部分中有 {count} 個正常", "work.full": "{all} 個部分中有 {count} 個正常。",
  "again": "重新連接", "newKey": "提供新的密鑰", "giveKey": "提供密鑰", "goOn": "繼續使用密鑰", "finish": "完成連接",
  "yours.signed_out": "它的帳戶被登出了，重新連接後就能恢復。", "yours.refused": "它不再接受她的密鑰，換上新的就能恢復。",
};
const hans: Said = {
  "is.works": "正常", "is.slow": "缓慢", "is.needs_you": "需要你处理", "is.down": "停了", "is.off": "关闭", "is.unchecked": "未检查",
  "for": "{is}，已有 {time}", "for.needs_you": "{is}，停了 {time}",
  "work": "{all} 个部分中有 {count} 个正常", "work.full": "{all} 个部分中有 {count} 个正常。",
  "again": "重新连接", "newKey": "提供新的密钥", "giveKey": "提供密钥", "goOn": "继续使用密钥", "finish": "完成连接",
  "yours.signed_out": "它的账号被登出了，重新连接后就能恢复。", "yours.refused": "它不再接受她的密钥，换上新的就能恢复。",
};
export const s = speaker<keyof typeof en>({ en, "zh-Hant-HK": hant, "zh-Hans": hans });
