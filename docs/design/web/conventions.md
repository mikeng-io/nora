---
class: design
subject: "how every page of the web app names, addresses and presents things"
owns:
  - web app convention: "a numbered rule that the pages for everybody and the control panel both follow"
area: web
links:
  - {to: docs/design/web/README.md, rel: uses}
  - {to: docs/design/web/control-panel.md, rel: uses}
---

# Web app conventions

One rule for each thing that two pages could do differently. Each has a number, so that a fault can name it.

`portal/src/conventions.test.ts` holds, over the built-in sample, A1 to A5, W1 to W3, T2, S7 and what an
accessibility checker can judge without laying a page out. What a page breaks today is listed in
`portal/src/conventions.red.ts` with the part of the work that repairs it: a fault that is not listed fails,
and so does an entry that no page shows any more. Contrast, size, what covers what, and the other rules
here are judged in review until a test of their own holds them.

## Addresses

- **A1** A collection is a plural noun, or one that has no plural, and one thing is `/<collection>/<id>`. No verbs.
- **A2** An id is short, opaque, lower case and needs no escaping: no type in front, no hash, no internal key.
  One function makes the address of a thing from its kind and id.
- **A3** One thing has one address, on every width.
- **A4** What narrows or orders a list is a query. What is one thing is never a query. The address of one thing
  does not carry the filter of its list; the way back does.
- **A5** One name for one thing in address, menu, heading and API. An [old address leads on](README.md#getting-around)
  for good, also one that stands in a chat.

## Words

- **W1** No word of the code reaches a page: no name of a tool, no internal term, no hash. What Nora serves
  without a name for people is shown as "something this version has no name for" and counts as a fault.
  Every tool of hers has a name in three languages.
- **W2** One word for one thing, everywhere, in each language:

| the thing | English | 繁體 | 简体 |
|---|---|---|---|
| this web place | the web app | 網頁版 | 网页版 |
| whether her parts work | Health | 運作狀況 | 运行状况 |
| who runs her | whoever runs Nora | 管理 Nora 的人 | 管理 Nora 的人 |
| people and their rooms | group | 群組 | 群组 |
| the page about this Nora | This Nora | 這個 Nora | 这个 Nora |
| letting an account in again | Connect again | 重新連接 | 重新连接 |
| what she did by looking back | Reflection | 反思 | 反思 |

- **W3** The sample answers in the shape and with the kind of value the real API sends, as noted beside the
  contract in `portal/contract/shapes.json`: ids as she makes them, her tools' own names, a model with a
  stroke in its name, a name of forty letters. A sample that is tidier than she is hides what a page does.
- **W4** A button says what it does, not where the thing lives.

## Table, list or cards

- **T1** A table when rows share three or more values that somebody compares or looks for. A list when each
  row is a name, one line and how it stands. Cards only where the picture is the thing, or as a summary that
  leads on.
- **T2** A table is a table: a caption, column headings with `scope="col"`, a row's name with `scope="row"`,
  headings that a screen reader hears and sorting from a heading. Nothing that looks like a table is made of
  anything else.
- **T3** The panel has one table component, built from ready parts. Columns are declared, never written as markup.
- **T4** The first column says what the row is, in words. Text stands left, numbers right in figures of one
  width with the unit in the heading. At most seven columns, and none that is empty in most rows.
- **T5** A heading sorts, and says which way; a number begins with the largest, a day with the newest. Only what
  is whole is sorted in the browser: a list read in parts is sorted by Nora or not at all.
- **T6** Filters stand above, in the address, each once, with how many rows match. "Clear" stands once.
- **T7** The heading stays while the page scrolls.
- **T8** A list read in parts shows 25 rows, with "Newer" and "Older" and the place in the address.
- **T9** A row opens one way: its name is a link to its own page, and the whole row can be pressed.
- **T10** On a phone a table is a list of name, one line and how it stands, the rest on the thing's page.
  Sorting and filters are behind one button.

## Information, not data

- **I1** Each row and page says what happened, to what, what came of it and whether the reader must do
  something. What can't be said is said to be unknown.
- **I2** The page of one thing begins with that sentence. Figures come after, tokens and calls last, folded.
- **I3** Two rows that differ in what happened never read the same.
- **I4** The same failure again and again is one row with a count and since when.
- **I5** A number has its meaning beside it, and one thing has one total on all pages.
- **I6** A setting back to its default says what the default is.

## Status, time, numbers, empty, error, loading

- **S1** A mark and one word, the same word for the same fault on every page, and why beside it. Red only for
  what somebody has to look at. For how a thing stands: Works, Slow, Needs you, Down, Off, Not checked. For
  what is over: Done, Partly, Failed, Nothing to do, Running, Not known.
- **S2** In a list by days the time of day; "ago" only for whether something is alive, never in a column with
  dates. The whole date on hover and touch. A length of time in the unit a person would say.
- **S3** Three figures and a short unit in text and cards, all figures in the table that is there for them.
  None, not known and does not apply are three different things.
- **S4** An empty place says what will stand there and what brings it, with the one step that does; a search
  without a match offers "Clear".
- **S5** What can't be shown is said once for each cause, with what it means and "Try again".
- **S6** The page's name stands at once. What was shown stays while it is read again.
- **S7** Every page has one first-level heading and one main region, also one that is not there or can't be read.
