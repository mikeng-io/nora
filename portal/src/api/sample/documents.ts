// What the sample's documents hold. The walk as it is now is written in blocks; everything else is in
// the stored form of today, as every document Nora has written is.
import { WALK } from "../../circle/sampleCity";
import type { Node, Root } from "../../blocks/blocks";
import type { LngLat } from "../proposed";
import { at } from "./common";
import { samplePlace } from "./days";
import { mediaOf, type Picture } from "./pictures";

const spot = (name: string, [lng, lat]: LngLat) => ({ name, lat, lng });
const picture = (name: Picture, alt: string) => ({ media: mediaOf(name), alt });
const EAST = picture("east", "A wide path that winds down between green slopes"), STAIRS = picture("stairs", "Steep stairs over the shoulder of a hill");

/** The day of a time, as it is written in a document. */
const dayOf = (iso: string) => { const d = new Date(iso); return [d.getFullYear(), d.getMonth() + 1, d.getDate()].map((n) => String(n).padStart(2, "0")).join("-"); };

const walk = (now: Date): Root => ({
  type: "Page",
  props: { title: "The Peak on Sunday", subtitle: "The walk, the way back and what to bring", cover: picture("peak", "Hills laid one behind another, and a dotted way up to the highest") },
  children: [
    { type: "Text", props: { text: "We go up **before the heat** and are down for lunch. Theo has the car, and whoever is late takes the bus with the code `PEAK-SUN`.\n\n> “Something salty this time.” Mei, on Tuesday" } },
    { type: "Grid", props: { columns: 3 }, children: [
      { type: "Figure", props: { label: "Walking", value: "2 h 30", detail: "with a stop at the top" } },
      { type: "Figure", props: { label: "Coming along", value: 4, target: 6, detail: "Ravi and Mei's sister to say" } },
      { type: "Figure", props: { label: "Until you leave", date: dayOf(at(7, 8, 40, now)), time: "08:40" } },
    ] },
    { type: "Section", props: { title: "The way up and down" }, children: [
      { type: "Plan", props: { stops: [
        { title: "Meet at Flat 12", when: "08:40", place: spot("Flat 12", samplePlace("flat").at) },
        { title: "Start at the north gate", when: "09:10", text: "Toilets are here, not at the top.", place: spot("The north gate", WALK.gate) },
        { title: "Café at the top", when: "10:30", text: "For as long as it takes.", place: spot("The Peak", samplePlace("peak").at) },
        { title: "Down by the east path", when: "12:00", place: spot("The east path", WALK.eastPath) },
      ] } },
      { type: "Compare", props: { options: [
        { title: "East path", best: true, picture: EAST, facts: [{ label: "Time", value: "50 min" }, { label: "Underfoot", value: "Wide and dry" }] },
        { title: "The stairs", picture: STAIRS, facts: [{ label: "Time", value: "35 min" }, { label: "Underfoot", value: "Steep, 600 steps" }] },
      ] } },
      { type: "Chart", props: { kind: "line", unit: "m", caption: "Height along the way: it climbs for five kilometres to the café and comes down over three", data: ([["Start", 60], ["1 km", 90], ["2 km", 150], ["3 km", 250], ["4 km", 340], ["Café, 5 km", 400], ["6 km", 310], ["7 km", 170], ["8 km", 80]] as const).map(([label, value]) => ({ label, value })) } },
      { type: "Pictures", props: { caption: "Up through the trees, the ridge at ten, and the harbour on the way down.", items: [
        picture("trees", "A pale path between dark trees"), picture("ridge", "Blue ridges in the morning"), picture("harbour", "The city over the harbour"),
      ] } },
    ] },
    { type: "Section", props: { title: "Who and what" }, children: [
      { type: "Grid", props: { columns: 2 }, children: [
        { type: "List", props: { title: "Before you leave", rows: [{ title: "First aid kit", who: "Theo", tick: true }, { title: "Snacks", note: "Something salty", who: "Mei", tick: true }, { title: "Map and water", who: "Ines", tick: true }] } },
        { type: "Facts", props: { items: [{ label: "Weather", value: "Dry, 17°", mark: "good" }, { label: "Table at the café", value: "Held until eleven", mark: "late" }, { label: "Bus home", value: "May not run", mark: "risk" }, { label: "Dogs", value: "Welcome" }] } },
      ] },
      { type: "Table", props: { columns: ["Who", "Comes from", "Eats", "Paid"], align: ["left", "left", "left", "right"], rows: [["Theo", "Flat 12", "Anything", "$120"], ["Mei", "Central", "No nuts", "$0"], ["Ines", "Flat 12", "Vegetarian", "$120"]], footer: ["Total", "", "", "$240"] } },
      { type: "Schedule", props: { caption: "Around the walk", start: "08:00", end: "19:00", lanes: [
        { name: "Saturday", blocks: [{ from: "17:00", to: "18:30", title: "Shopping", note: "Mei and Ravi" }] },
        { name: "Sunday", blocks: [{ from: "08:40", to: "13:00", title: "The walk", mark: "care", note: "Leave on time" }, { from: "13:30", to: "15:00", title: "Lunch" }] },
        { name: "Monday", blocks: [{ from: "08:40", to: "13:00", title: "If it rained", note: "The same again" }] },
      ] } },
    ] },
    { type: "Section", props: { title: "If things change" }, children: [
      { type: "Diagram", props: { caption: "What we do when it rains at eight", source: "flowchart LR\n  A{Rain at eight?} -->|No| B[The walk, as planned]\n  A -->|Yes| C[Breakfast at Flat 12]\n  C -->|the day after| D[Walk on Monday]" } },
      { type: "Map", props: { caption: "Where to wait when it pours", places: [spot("The café", samplePlace("peak").at), spot("The shelter", WALK.shelter)] } },
      { type: "Note", props: { title: "Bring a layer for the top", text: "It is windy there, also when the street is warm.", mark: "care" } },
      { type: "More", props: { items: [{ title: "What if I am late?", text: "Take the bus from Central and meet us at the north gate at ten." }, { title: "Can children come?", text: "Yes, by the east path both ways." }] } },
    ] },
    { type: "Section", props: { title: "People and sources" }, children: [
      { type: "Grid", props: { columns: 2 }, children: [
        { type: "List", props: { title: "Who to call", rows: [{ title: "The café", note: "Holds a table until eleven", call: "555 0101" }, { title: "Theo", note: "Has the car", call: "555 0102" }] } },
        { type: "List", props: { title: "Where this comes from", rows: [{ title: "Country park trail notes", link: "https://example.com/trail", read: "2026-12-12" }, { title: "The café's opening hours", link: "https://example.com/hours", read: "2026-12-14" }] } },
      ] },
      { type: "List", props: { title: "At the café", seats: 4, groups: [
        { title: "Table 3", note: "By the window", rows: [{ title: "Ines", who: "Vegetarian", answer: "yes" }, { title: "Mei", who: "No nuts", answer: "yes" }, { title: "Ravi", answer: "none", note: "Has not answered" }] },
        { title: "Table 4", rows: [{ title: "Theo", answer: "yes" }, { title: "Mei's sister", answer: "maybe" }] },
      ] } },
    ] },
  ] satisfies Node[],
});

/** The walk as it was first written. */
const walkBefore = {
  props: { title: "The Peak on Sunday", subtitle: "The walk, the way back and what to bring" },
  children: [
    { type: "Section", props: { title: "The short version" }, children: [
      { type: "Markdown", props: { text: "Meet at **Flat 12 at 08:40**. The loop takes about **two and a half hours**, and the café at the top opens at ten." } },
      { type: "Grid", props: { columns: 3 }, children: [
        { type: "Stat", props: { label: "Walking", value: "2 h 30", detail: "with a stop at the top" } },
        { type: "Stat", props: { label: "Climb", value: "310 m", detail: "steep for the first half hour" } },
        { type: "Stat", props: { label: "Forecast", value: "19 °C", detail: "dry until mid-afternoon" } },
      ] },
    ] },
    { type: "Section", props: { title: "Plan" }, children: [
      { type: "Timeline", props: { items: [
        { label: "08:40", title: "Meet at Flat 12" },
        { label: "09:10", title: "Start at the north gate", text: "Toilets are here, not at the top." },
        { label: "10:30", title: "Café at the top" },
        { label: "12:00", title: "Down by the east path" },
      ] } },
      { type: "Map", props: { caption: "Where the path comes out", places: [spot("The Peak", samplePlace("peak").at)] } },
      { type: "Chart", props: { kind: "line", unit: "m", caption: "Height on the way: most of the climb is in the first half hour", data: [["08:40", 60], ["09:10", 90], ["09:40", 290], ["10:30", 400], ["11:10", 370], ["12:00", 350], ["12:40", 60]].map(([label, value]) => ({ label, value })) } },
      { type: "Callout", props: { tone: "warning", title: "Bring water", text: "Nothing is sold on the way up." } },
    ] },
    { type: "Section", props: { title: "Who brings what" }, children: [
      { type: "Checklist", props: { title: "Before you leave", items: [{ text: "First aid kit", owner: "Theo" }, { text: "Snacks", note: "Something salty this time", owner: "Mei" }, { text: "Map and water", owner: "Ines" }, { text: "A layer for the top" }] } },
    ] },
    { type: "Section", props: { title: "Sources" }, children: [
      { type: "Sources", props: { items: [{ title: "Country park trail notes", url: "https://example.com/trail", asOf: "2026-12-12" }] } },
    ] },
  ],
};

/** Those that are still in the stored form of today, which the translator reads. */
const STORED: Record<string, { props: object; children: object[] }> = {
  "doc-boiler": {
    props: { title: "Boiler repair: what the plumber said", subtitle: "Tuesday morning, Theo is in" },
    children: [
      { type: "Section", props: { title: "What is wrong" }, children: [
        { type: "Markdown", props: { text: "The **pressure valve** leaks, so the boiler shuts itself off. The burner is fine and does not need replacing." } },
        { type: "Grid", props: { columns: 2 }, children: [
          { type: "Stat", props: { label: "Quoted", value: "$1,450", detail: "part and labour" } },
          { type: "Stat", props: { label: "Time", value: "1 h 30", detail: "hot water off meanwhile" } },
        ] },
        { type: "Callout", props: { tone: "info", title: "Before Tuesday", text: "Clear the cupboard under the boiler." } },
      ] },
      { type: "Section", props: { title: "Who does what" }, children: [
        { type: "Table", props: { columns: ["Who", "What"], rows: [["Theo", "Lets the plumber in"], ["Ines", "Pays half"]] } },
        { type: "Contact", props: { items: [{ name: "The plumber", role: "Coming on Tuesday", note: "Rings the bell twice" }] } },
      ] },
      { type: "Section", props: { title: "If it goes off again" }, children: [
        { type: "Mermaid", props: { caption: "What to try before calling", source: "flowchart TD\n  A[It goes off] -->|wait ten minutes| B[Press reset]\n  B -->|it stays on| C[Carry on]\n  B -->|it goes off again| D[Call the plumber]" } },
      ] },
    ],
  },
  "doc-rota": {
    props: { title: "Who cleans what", subtitle: "Until the new flatmate moves in" },
    children: [
      { type: "Section", props: { title: "Every week" }, children: [
        { type: "Table", props: { columns: ["What", "Who"], rows: [["Kitchen", "Ines"], ["Bathroom", "Theo"], ["Stairs", "whoever is home on Saturday"]] } },
      ] },
    ],
  },
  "doc-kyoto": {
    props: { title: "Kyoto in March", subtitle: "Five days, mostly on foot" },
    children: [
      { type: "Section", props: { title: "Where it stands" }, children: [
        { type: "Grid", props: { columns: 2 }, children: [
          { type: "Countdown", props: { label: "Until you land", date: "2027-03-14", detail: "a Sunday" } },
          { type: "Progress", props: { label: "Put aside", value: 6200, max: 9500, detail: "for flights and the four nights" } },
        ] },
        { type: "Chart", props: { kind: "donut", unit: "HK$", caption: "Where it goes, for one person", data: [{ label: "Flights", value: 4200 }, { label: "The room", value: 3100 }, { label: "Food", value: 1500 }, { label: "Trams and tickets", value: 700 }] } },
      ] },
      { type: "Section", props: { title: "The days" }, children: [
        { type: "Timeline", props: { items: [
          { label: "Day 1", title: "Arrive, walk the river", text: "Nothing booked. Early night." },
          { label: "Day 2", title: "Higashiyama before eight", text: "The lanes fill up by ten." },
          { label: "Day 3", title: "Arashiyama and back by tram" },
          { label: "Day 4", title: "Paper workshop", text: "Booked for two." },
          { label: "Day 5", title: "Market, then the airport train" },
        ] } },
      ] },
      { type: "Section", props: { title: "Still open" }, children: [
        { type: "Callout", props: { tone: "warning", title: "Your passport ends in March", text: "Renew it before the flights are booked." } },
        { type: "Accordion", props: { items: [{ title: "Rooms you looked at", text: "The one by the river is **quiet** and ten minutes from the tram.\n\nThe one by the station is cheaper, and louder." }, { title: "If it rains", text: "Swap day three with the paper workshop. They said yes to either day." }] } },
      ] },
    ],
  },
};

/** A group's own matters in Traditional Chinese: its text may break between any two characters, which tables, figures and names must survive. */
const dinner = (): Root => ({
  type: "Page",
  props: { title: "年廿八大掃除同團年飯安排：分工、座位同預算", subtitle: "朝早掃除，夜晚食飯，有改動喺群組講一聲" },
  children: [
    { type: "Grid", props: { columns: 4 }, children: [
      { type: "Figure", props: { label: "預算", value: "HK$12,800" } },
      { type: "Figure", props: { label: "已經使咗", value: "HK$9,460", detail: "訂金同乾貨" } },
      { type: "Figure", props: { label: "每人分擔", value: "HK$1,066" } },
      { type: "Figure", props: { label: "上次結餘", value: "−HK$1,200", mark: "care" } },
    ] },
    { type: "Section", props: { title: "邊個做乜" }, children: [
      { type: "Table", props: { caption: "大掃除輪值表", columns: ["日期", "負責人", "工作", "開始時間", "要買嘅嘢", "費用"], align: ["left", "left", "left", "left", "left", "right"], rows: [
        ["2月14日（星期六）", "陳樂兒", "抹窗同洗窗簾", "上午九點", "玻璃水、舊報紙", "HK$120"],
        ["2月15日（星期日）", "黃子軒", "清雪櫃、丟過期食物", "上午十點半", "垃圾袋", "HK$45"],
        ["2月16日（星期一）", "李詠琳同阿謙", "廚房油污", "下晝兩點", "除油劑、百潔布", "HK$230"],
      ], footer: ["合計", "", "", "", "", "HK$395"] } },
      { type: "Schedule", props: { caption: "年廿八當日", start: "09:00", end: "22:00", lanes: [
        { name: "樂兒", blocks: [{ from: "09:00", to: "12:00", title: "抹窗同洗窗簾", note: "記得開窗吹乾" }, { from: "18:00", to: "22:00", title: "團年飯" }] },
        { name: "子軒", blocks: [{ from: "10:30", to: "13:00", title: "清雪櫃" }, { from: "15:00", to: "17:00", title: "攞盆菜", mark: "late", note: "五點前要攞" }] },
        { name: "詠琳", blocks: [{ from: "14:00", to: "17:30", title: "廚房油污" }, { from: "18:00", to: "22:00", title: "團年飯" }] },
      ] } },
    ] },
    { type: "Section", props: { title: "使咗幾多" }, children: [
      { type: "Chart", props: { kind: "donut", unit: "HK$", caption: "團年飯嘅錢去咗邊", data: [{ label: "盆菜連配菜", value: 6200 }, { label: "飲品同生果", value: 1480 }, { label: "年花同揮春", value: 980 }, { label: "清潔用品", value: 800 }] } },
      { type: "Chart", props: { kind: "bar", unit: "HK$", caption: "各人代支之後嘅找數", data: [{ label: "樂兒", value: 1340 }, { label: "子軒", value: -420 }, { label: "詠琳", value: -920 }] } },
      { type: "Facts", props: { items: [{ label: "盆菜訂金", value: "HK$2,000，已經畀咗", mark: "good" }, { label: "尾數", value: "攞嗰日付現金，唔收支票", mark: "care" }, { label: "取消限期", value: "2月11日之前", mark: "late" }] } },
    ] },
    { type: "Section", props: { title: "座位同清單" }, children: [
      { type: "List", props: { title: "團年飯座位", seats: 4, groups: [
        { title: "大枱", note: "近窗口", rows: [{ title: "樂兒", answer: "yes" }, { title: "子軒", answer: "yes", note: "唔食牛" }, { title: "詠琳", answer: "maybe" }, { title: "阿謙", answer: "none" }, { title: "嘉怡姨姨", answer: "no", note: "返咗鄉下" }] },
        { title: "細枱", rows: [{ title: "婆婆", answer: "yes" }, { title: "表妹", answer: "no" }] },
      ] } },
      { type: "List", props: { title: "出發前要買齊", rows: [{ title: "盆菜爐同石油氣罐", who: "子軒", tick: true }, { title: "紙碗、紙杯、公筷同廚房紙", who: "詠琳", tick: true }, { title: "利是封", tick: true }] } },
      { type: "Note", props: { title: "大廈電梯年廿八下晝維修", text: "兩點至四點只得一部電梯，搬嘢要預早。", mark: "care" } },
      { type: "More", props: { items: [{ title: "落雨點算？", text: "照舊喺屋企食，年花改為年廿九先去買。" }] } },
    ] },
  ] satisfies Node[],
});

/** What a version of a document holds, as Nora's store would give it. */
export function written(id: string, revision: number, now: Date): { [key: string]: unknown } {
  if (id === "doc-dinner") return { blocks: 1, root: dinner() };
  if (id !== "doc-hill") return { version: 1, root: { type: "Page", ...STORED[id]! } };
  if (revision > 2) return { blocks: 1, root: walk(now) };
  return { version: 1, root: { type: "Page", ...walkBefore, children: revision === 2 ? walkBefore.children : walkBefore.children.slice(0, 2) } };
}
