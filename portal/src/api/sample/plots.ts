// What the sample's four people talk about in half a year. Each plot is one matter from its first
// words to its end; ./graph.ts tells it several times over, with other names and other words.

/** Who speaks: one of the four, Nora, or 1, 2 and 3 for whoever began it and the others in turn. */
type Who = "I" | "T" | "M" | "R" | "N" | "1" | "2" | "3";
/** A line in one of several wordings. */
export type Line = [Who, ...string[]];
export type Plot = {
  room: "hikers" | "flat";
  /** How often it comes up and how long it takes, in days, and the hours it is talked about. */
  every: number; days: number; hour: number;
  slots: Record<string, string[]>;
  said: Line[];
  /** What Nora looks up, and what code counts. */
  looked?: string; counted?: string;
  /** What she takes from it: how she got there, how sure she is, and the sentence. */
  holds: ["told" | "deduced" | "induced" | "abduced", "low" | "medium" | "high", string][];
  means: string; steps: string[];
  told: string[]; end: Line;
  place?: string; topic: string;
};

const IN = ["in", "in!", "count me in", "yes please", "in, if we start before nine", "yes but i need to be back by three", "in. bringing the stove", "obviously"];
const OUT = ["can't this week", "working, next time", "skip me this once, sorry", "family thing, send pictures"];
const HOME = ["home. legs gone. worth it", "everyone down safe, thank you for waiting at the top", "shower, noodles, bed. good one", "that view though", "i can't feel my knees and i regret nothing"];

export const PLOTS: Plot[] = [
  {
    room: "hikers", every: 7, days: 3, hour: 20, topic: "Sunday walks", place: "peak",
    slots: {
      hill: ["the ridge path", "the reservoir loop", "the lighthouse walk", "the east steps", "the island loop", "the old quarry trail", "the bamboo path", "the two-peaks walk"],
      hour: ["8:40", "9:00", "8:15", "9:30"], sky: ["dry until three", "cloud on the top, no rain", "clear and windy", "hot by eleven", "a shower at noon, then sun"],
    },
    said: [
      ["1", "who's up for {hill} on sunday", "{hill} this sunday? it's been ages", "sunday. {hill}. no excuses", "thinking {hill} for sunday, thoughts?"],
      ["2", ...IN], ["3", ...IN, ...OUT],
      ["1", "meeting at {hour} then", "{hour} at the usual corner?", "can everyone do {hour}"],
      ["2", "is there water on the way up", "how steep is it, honestly", "do we need the poles", "which side has the shade"],
      ["1", "there's a tap at the halfway hut", "steep for twenty minutes and then lovely", "bring more water than you think", "there's a kiosk but it was shut last time"],
      ["3", "i'll bring the good snacks", "last time somebody forgot the snacks. it was me", "packing a layer this time"],
    ],
    looked: "Looked up Sunday's weather for {hill}: {sky}",
    holds: [["told", "high", "Sunday's walk is {hill}, meeting at {hour}."], ["deduced", "medium", "The weather for Sunday is good enough: {sky}."]],
    means: "Keep Sunday's walk on {hill} together: who comes, when and where", steps: ["Check the sky the evening before", "Tell the room when and where to meet"],
    told: ["Sunday: {hill}, meeting at {hour}. The forecast says {sky}.", "All set for {hill}. {hour}, usual corner. It should be {sky}."],
    end: ["2", ...HOME],
  },
  {
    room: "hikers", every: 16, days: 5, hour: 19, topic: "Eating out", place: "kiln",
    slots: { table: ["the noodle place by the market", "Harbour Lane", "Kiln Street", "the rooftop place", "the dumpling counter", "that new curry kitchen"], day: ["thursday", "friday", "saturday"], n: ["four", "six", "five"] },
    said: [
      ["1", "dinner {day}? i owe everyone one", "are we eating together {day} or is that a dream", "i want {table} and i want company. {day}?"],
      ["2", "yes. somewhere we don't have to shout", "yes!! not too late though", "in, i can be there by seven"],
      ["3", "is it a place you can book", "they never pick up the phone there", "can we sit outside"],
      ["1", "table for {n} then", "that makes {n} of us", "i'll say {n}, someone always turns up"],
      ["2", "last time we waited forty minutes on the pavement", "please let's not queue again", "i'll go early and hold the table"],
    ],
    looked: "Looked up {table}: open {day}, tables for {n} until nine", counted: "{table} has come up in four dinners in two months",
    holds: [["told", "high", "Dinner on {day} is for {n}."], ["deduced", "medium", "{table} takes {n} without a booking before seven."], ["abduced", "low", "A table inside may suit this group better: noise has come up twice."]],
    means: "Settle where the {n} of you eat on {day}", steps: ["Find a table for {n}", "Say in the room which place it is", "Send the way there an hour before"],
    told: ["{table} has room for {n} on {day} at seven. I'd go before half past.", "It's {table}, {day} at seven, {n} of you."],
    end: ["3", "that was so good", "full. happy. thank you", "the owner remembers us now", "we should just live there"],
  },
  {
    room: "flat", every: 15, days: 9, hour: 9, topic: "The flat's bills",
    slots: { bill: ["electricity", "water", "internet", "gas"], more: ["a bit more than last time", "less than last time", "about the same as last time"] },
    said: [
      ["T", "{bill} bill came", "there's a {bill} letter on the table", "{bill} again already??"],
      ["I", "i've got it, i'll send the split", "paid the {bill}, ill send the split", "on it"],
      ["T", "you're a saint", "sent you my half", "i keep forgetting, thank you", "how much is mine"],
      ["I", "same as always, half", "it's {more}", "no rush"],
    ],
    counted: "The {bill} bill: {more}",
    holds: [["told", "high", "The {bill} bill is paid and Theo owes half."]],
    means: "Remind Theo of his half of the {bill} bill, once", steps: ["Wait a week, then ask"],
    told: ["Theo, the {bill} split is still open. Half is yours."],
    end: ["T", "done, sorry!", "paid paid paid", "sent. i'm a menace"],
  },
  {
    room: "flat", every: 24, days: 6, hour: 21, topic: "Repairs at home",
    slots: { thing: ["kitchen tap", "window latch", "washing machine", "hall light", "shower drain", "front door lock"], day: ["tuesday", "thursday", "wednesday"] },
    said: [
      ["1", "the {thing} is doing the thing again", "so. the {thing}. it's not good", "did you touch the {thing} or did it just give up"],
      ["2", "oh no", "i thought i fixed that", "it was fine this morning i swear"],
      ["1", "someone can come {day}", "found a person, {day} morning", "they said {day}, between nine and never"],
      ["2", "i can be in", "i'm working from home that day", "can you leave the key"],
    ],
    looked: "Looked up who repairs a {thing} nearby",
    holds: [["told", "high", "Someone comes for the {thing} on {day}."], ["abduced", "low", "The {thing} may need replacing: it is the second time this year."]],
    means: "See that the {thing} gets repaired", steps: ["Remind whoever is in the evening before", "Ask how it went"],
    told: ["Someone comes for the {thing} tomorrow morning. Is one of you in?", "How did it go with the {thing}?"],
    end: ["2", "fixed. he said never touch it again", "it works. i'm scared to breathe near it", "all good, took ten minutes"],
  },
  {
    room: "hikers", every: 14, days: 3, hour: 18, topic: "Football", place: "pitch",
    slots: { n: ["two", "one", "three"], hour: ["8", "7", "half eight"] },
    said: [
      ["T", "pitch is booked, {hour} on sunday. need {n} more", "football sunday {hour}. i need {n} humans", "we are {n} short for football again"],
      ["R", "in", "in, my shoes are at theo's", "in but i'm in goal, my ankle"],
      ["M", "can't, sorry!", "i'll come and shout", "ask me when it's under thirty degrees"],
      ["I", "i'll play if nobody better turns up", "in for the first half", "watching with snacks counts right"],
    ],
    counted: "Football has been short of players three times out of five",
    holds: [["told", "high", "Football is on Sunday at {hour}, {n} short."], ["induced", "medium", "Football fills up on the day itself, seldom before."]],
    means: "Find {n} more for football on Sunday", steps: ["Ask those who said maybe", "Tell Theo who is in"],
    told: ["Theo, that makes a full side. Ravi is in goal.", "Still {n} short for tonight. Anyone?"],
    end: ["R", "we lost and it was beautiful", "4 3!!! did you see it", "ice. so much ice"],
  },
  {
    room: "hikers", every: 26, days: 6, hour: 22, topic: "Print nights", place: "studio",
    slots: { made: ["postcards", "a two-colour poster", "tote bags", "labels for the jam", "a card for ravi"], day: ["monday", "wednesday"] },
    said: [
      ["M", "come make something {day}, i have too much ink", "studio's free {day}. printing {made}, who wants in", "print night {day}? the big press works again"],
      ["I", "yes, i've got an idea for {made}", "yes!! can i bring the bad drawings", "i'll bring dinner"],
      ["T", "maybe, depends on work", "i only print by accident but ok", "will there be the good tea"],
      ["M", "bell is still broken, shout", "third floor, throw something at the window", "wear something you hate"],
    ],
    counted: "Three print nights since the summer, all on weekdays",
    holds: [["told", "high", "Print night is on {day} at Mei's studio: {made}."], ["told", "high", "The bell at the studio is broken."]],
    means: "Get everyone into Mei's studio on {day}", steps: ["Remind them about the bell"],
    told: ["Print night tonight. The bell is broken, so shout when you're downstairs."],
    end: ["I", "my hands are blue and i'm so happy", "best thing i've made all year", "mei you are magic"],
  },
  {
    room: "hikers", every: 19, days: 4, hour: 13, topic: "Things lent",
    slots: { thing: ["tent", "drill", "camping stove", "good suitcase", "ladder", "film camera", "sleeping mat"] },
    said: [
      ["1", "does anyone have a {thing} i can borrow", "who has the {thing} right now", "important question: where is my {thing}"],
      ["2", "i do! it's under the bed", "me, sorry, since the summer", "yes, come and get it"],
      ["1", "you're the best", "i'll bring it back this time, i swear", "need it for the weekend"],
      ["2", "one leg is a bit bent", "charge it first", "no rush giving it back"],
    ],
    holds: [["told", "high", "{1} has {2s} {thing}."]],
    means: "Ask {1} to bring the {thing} back", steps: ["Wait until after the weekend"],
    told: ["{1}, the {thing} is still with you. No hurry."],
    end: ["1", "returned!! with interest", "it's back, i even cleaned it", "gave it back at the pitch"],
  },
  {
    room: "flat", every: 8, days: 1.4, hour: 18, topic: "The shopping",
    slots: { a: ["oat milk", "rice", "eggs", "dish soap", "coffee", "lemons"], b: ["bin bags", "ginger", "that bread", "chilli oil", "toothpaste", "tofu"] },
    said: [
      ["1", "going past the shop, need anything", "we're out of {a} again", "whoever finished the {a}, i know it was you"],
      ["2", "{a} and {b} please", "{b}!! and something sweet", "just {b}. and {a}. and hope"],
      ["1", "on it", "ok but you're cooking", "they only had the big one"],
    ],
    holds: [["told", "high", "The flat is out of {a}."]],
    means: "Keep the list for the flat: {a} and {b}", steps: [],
    told: ["The list so far: {a}, {b}."],
    end: ["1", "got all of it", "home with everything except the one thing", "carried it up myself, applaud please"],
  },
  {
    room: "hikers", every: 34, days: 11, hour: 23, topic: "Birthdays",
    slots: { gift: ["a proper headlamp", "the plant she keeps looking at", "a print of the ridge", "a week of not being asked for anything", "that pan"], cake: ["lemon", "sesame", "chestnut"] },
    said: [
      ["I", "what do we get for the birthday. ideas now", "somebody has a birthday in ten days and somebody else forgot", "gift ideas, quickly, before they read this"],
      ["2", "{gift}?", "i vote {gift}", "last year's was hard to beat. {gift}"],
      ["3", "i'm in for a third", "can we do {cake} cake", "yes and {cake} cake please"],
      ["I", "i'll order it, you do the cake", "ok, decided", "nobody say anything in the other room"],
    ],
    looked: "Looked up {gift}: arrives in three days",
    holds: [["told", "high", "The present is {gift}, split three ways."], ["told", "medium", "The cake is {cake}."]],
    means: "See that the present and the cake are there on the day", steps: ["Check that the present has arrived", "Remind whoever does the cake"],
    told: ["The present should have arrived today. Has anyone seen it?", "Tomorrow is the day. The cake is {cake}."],
    end: ["2", "she cried. we win", "best birthday in years, he said", "the cake survived the bus. just"],
  },
  {
    room: "hikers", every: 22, days: 5, hour: 12, topic: "Films",
    slots: { film: ["the long one about the sea", "the one with the lift", "the old detective one", "the documentary about bees", "the one everyone cried at"], day: ["thursday", "saturday"] },
    said: [
      ["1", "has everyone seen {film}", "they're showing {film} again {day}", "film {day}? {film}"],
      ["2", "no and i want to", "twice. i'd go again", "is it three hours. be honest"],
      ["3", "not me, i'd fall asleep", "in if there's popcorn", "seen it, take tissues"],
      ["1", "seven o'clock one?", "i'll get the seats", "back row, always"],
    ],
    looked: "Looked up when {film} is on: {day} at seven and half past nine",
    holds: [["told", "high", "Some of you want to see {film} on {day}."], ["abduced", "low", "The early showing may go down better: the last late one lost half the room."]],
    means: "Get {film} into everyone's {day}", steps: ["Say which showing it is"],
    told: ["{film} is on at seven on {day}. The later one ends after midnight."],
    end: ["2", "i need to sit in silence for an hour", "ok that was wonderful", "popcorn was the best part"],
  },
  {
    room: "hikers", every: 30, days: 4, hour: 8, topic: "Days on the water", place: "pier",
    slots: { island: ["the long island", "the little one with the cats", "the one with the good beach"], boat: ["9:20", "8:45", "10:10"] },
    said: [
      ["1", "ferry day? {island}", "i need the sea. {island} on saturday?", "{island}, saturday, swimming things"],
      ["2", "yes, i'll bring the big umbrella", "is the seafood place open again", "i get seasick but yes"],
      ["3", "which boat", "the slow one please", "is it the pier with the good bakery"],
      ["1", "the {boat}", "{boat} or we miss lunch", "aiming for the {boat}"],
    ],
    looked: "Looked up Saturday's boats to {island}: {boat}, then every two hours",
    holds: [["told", "high", "Saturday is {island}, on the {boat} boat."]],
    means: "Have everyone on the {boat} boat on Saturday", steps: ["Remind them the night before", "Say when the last boat comes back"],
    told: ["Boat at {boat} tomorrow. The last one back leaves at half past seven."],
    end: ["3", "sand in everything, forever", "we made the last boat by four seconds", "burnt. blissful"],
  },
  {
    room: "flat", every: 40, days: 8, hour: 20, topic: "When someone is away",
    slots: { days: ["four", "six", "nine"], plant: ["the fern", "the big one by the window", "the chillies"] },
    said: [
      ["1", "i'm away for {days} days from friday", "gone for {days} days, be nice to {plant}", "back in {days} days. {plant} is thirsty, just so you know"],
      ["2", "i'll water {plant}", "{plant} and i have an understanding", "remind me or it dies"],
      ["1", "every second day, not more", "the small can, not the big one", "it likes to be spoken to"],
    ],
    holds: [["told", "high", "{plant} needs water every second day while {1} is away."]],
    means: "Keep {plant} alive while {1} is away", steps: ["Remind {2} on the second day", "Remind {2} on the fourth day"],
    told: ["{2}, today is a day for water: {plant}. The small can."],
    end: ["1", "home! {plant} looks better than when i left", "it lived!!", "it even has a new leaf"],
  },
  {
    room: "hikers", every: 45, days: 26, hour: 21, topic: "Ravi's move",
    slots: { step: ["the lease", "the shipping boxes", "the farewell", "the visa papers"] },
    said: [
      ["R", "so. news. {step} is happening", "ok it's real now, i'm sorting {step}", "does anyone know anything about {step}"],
      ["M", "no. i refuse", "i'm happy for you and i hate it", "we're visiting every month, warn them"],
      ["I", "tell us what you need", "i can help with {step}", "one last big walk before you go, promise"],
      ["R", "a van and some courage", "february probably", "i'll cry later, send boxes"],
    ],
    looked: "Looked up what {step} takes",
    holds: [["told", "high", "Ravi is working on {step} for the move."], ["deduced", "medium", "That leaves until February for {step}."]],
    means: "Help Ravi get {step} done in time", steps: ["Ask in a week how it goes"],
    told: ["Ravi, how is it going with {step}? Two people offered to help."],
    end: ["R", "{step}: done. i can't believe it", "ticked off the list, thank you all", "sorted, thanks to mei"],
  },
];

/** Short talk that leads to nothing Nora has to do. */
export const CHATTER: { room: "hikers" | "flat"; said: Line[] }[] = [
  { room: "flat", said: [["1", "did you hear that at 3am"], ["2", "the cat or the neighbour"], ["1", "i honestly couldn't tell"]] },
  { room: "flat", said: [["1", "who left the window open"], ["2", "it was hot"], ["1", "there is a pigeon in the kitchen"], ["2", "i'm coming home"]] },
  { room: "flat", said: [["1", "soup on the stove, help yourself"], ["2", "you're my favourite person"]] },
  { room: "flat", said: [["1", "late tonight, don't wait"], ["2", "ok, i'll leave the light on"]] },
  { room: "flat", said: [["1", "parcel for you, it's heavy"], ["2", "that's the books"], ["1", "you have nowhere to put books"], ["2", "that's what the shelf is for"], ["1", "what shelf"]] },
  { room: "flat", said: [["1", "is it bin day"], ["2", "it was bin day"]] },
  { room: "flat", said: [["1", "lost my keys again"], ["2", "left coat pocket"], ["1", "how"]] },
  { room: "flat", said: [["1", "hot water's back"], ["2", "first shower is mine"]] },
  { room: "flat", said: [["1", "the plant has a flower??"], ["2", "i've been talking to it"]] },
  { room: "flat", said: [["1", "what's for dinner"], ["2", "whatever you're cooking"], ["1", "toast then"]] },
  { room: "hikers", said: [["1", "look at this sky"], ["2", "where is that"], ["1", "my own window, for once"]] },
  { room: "hikers", said: [["1", "rain. all day rain"], ["2", "good day for soup"], ["3", "good day for staying dead still"]] },
  { room: "hikers", said: [["1", "saw a boar on the path this morning"], ["2", "how big"], ["1", "we agreed not to discuss it"]] },
  { room: "hikers", said: [["1", "new shoes. blisters. worth it?"], ["2", "wear them round the house first"], ["1", "too late"]] },
  { room: "hikers", said: [["1", "who has the photos from last time"], ["2", "me, sending tonight"], ["3", "you said that in october"], ["2", "tonight."]] },
  { room: "hikers", said: [["1", "i made the noodles"], ["2", "and"], ["1", "we're ordering in"]] },
  { room: "hikers", said: [["1", "coffee tomorrow before work?"], ["2", "tide coffee at half eight"], ["1", "see you there"]] },
  { room: "hikers", said: [["1", "i've been thinking about that sandwich"], ["2", "the one on the island?"], ["1", "every day"]] },
  { room: "hikers", said: [["1", "does this look infected"], ["2", "please never send me that again"], ["3", "it's a mosquito bite, you'll live"]] },
  { room: "hikers", said: [["1", "train is stuck between stations"], ["2", "since when"], ["1", "twenty minutes. i've made friends"]] },
  { room: "hikers", said: [["1", "listening to that song on repeat"], ["2", "the one from the car?"], ["1", "the whole street knows it now"]] },
  { room: "hikers", said: [["1", "someone please tell me to go to bed"], ["2", "go to bed"], ["1", "no"]] },
  { room: "hikers", said: [["1", "mum says hello to all of you"], ["2", "hello mum"], ["3", "ask her for the dumpling recipe"], ["1", "she says come and learn it properly"]] },
  { room: "hikers", said: [["1", "who recommended this book. i'm a wreck"], ["2", "me. page 200?"], ["1", "page 200."]] },
  { room: "hikers", said: [["1", "typhoon signal's up"], ["2", "windows shut, kettle on"], ["3", "do we still have candles"]] },
  { room: "hikers", said: [["1", "i can see the whole harbour from here"], ["2", "wave"], ["1", "waving"]] },
];

/** What stays with her about how the rooms go and how she does, and what only Ines sees: beliefs that rest on many days. */
export const LASTING: { about: "you" | "hikers" | "flat" | "nora"; form: "trait" | "guess" | "culture" | "lesson"; reasoning: "induced" | "abduced"; confidence: "low" | "medium" | "high"; text: string; counted: string; /** By somebody it is not about. */ disputed?: true }[] = [
  { about: "hikers", form: "culture", reasoning: "induced", confidence: "high", text: "Plans in this room settle the night before, seldom sooner.", counted: "Eleven of fourteen plans settled after nine in the evening" },
  { about: "hikers", form: "culture", reasoning: "induced", confidence: "high", text: "A walk is decided once two people have said yes.", counted: "Nine walks went ahead on the second yes", disputed: true },
  { about: "hikers", form: "culture", reasoning: "induced", confidence: "medium", text: "Jokes come first here and the answer comes third.", counted: "The first reply is a joke in six of ten questions" },
  { about: "hikers", form: "culture", reasoning: "abduced", confidence: "low", text: "Nobody likes to be the first to say no.", counted: "The first no comes after the second yes, eight times of nine" },
  { about: "hikers", form: "culture", reasoning: "induced", confidence: "medium", text: "Noise matters when this group picks a place to eat.", counted: "Noise came up in five dinners of eight" },
  { about: "flat", form: "culture", reasoning: "induced", confidence: "high", text: "Whoever notices it first buys it, and it is squared at the end of the month.", counted: "Nineteen shops, split evenly to within a few dollars" },
  { about: "flat", form: "culture", reasoning: "induced", confidence: "medium", text: "Repairs get booked within two days of the first complaint.", counted: "Four repairs, booked after 1.6 days on average" },
  { about: "nora", form: "lesson", reasoning: "induced", confidence: "high", text: "In Sunday hikers, ask the evening before, not the morning of.", counted: "Reminders the evening before were answered seven times of eight" },
  { about: "nora", form: "lesson", reasoning: "induced", confidence: "medium", text: "One reminder is enough. A second one gets a joke instead of an answer.", counted: "Second reminders were answered once in five" },
  { about: "nora", form: "lesson", reasoning: "induced", confidence: "medium", text: "Two places to choose from get a decision, five do not.", counted: "Choices of two settled in a day, longer ones in four" },
  { about: "nora", form: "lesson", reasoning: "abduced", confidence: "low", text: "Say the weather with the plan. When it is left out, somebody asks.", counted: "The weather was asked for after three plans without it" },
  { about: "you", form: "trait", reasoning: "induced", confidence: "medium", text: "You bring the food when someone else brings the plan.", counted: "You offered food in six of nine evenings" },
  { about: "you", form: "guess", reasoning: "abduced", confidence: "low", text: "You write less in the weeks you work late.", counted: "Half as many messages in three late weeks" },
];
