---
class: design
subject: how the web app names, addresses and presents things
owns:
  - web app conventions: "the rules shared by individual pages and the control panel"
area: web
links:
  - {to: docs/design/web/README.md, rel: uses}
---

# Web app conventions

## Addresses

- **A1** Use a plural noun for a collection, or a mass noun such as activity or usage.
  One item lives at `/<collection>/<id>`. Keep verbs out of collection names.
- **A2** Give each item a short, opaque, lower-case id that needs no escaping.
  Keep type prefixes, hashes, internal keys, colons, strokes and percent signs out of it.
- **A3** An item keeps the same address on a phone and a desktop.
- **A4** Put filters, ordering and position in the list's query. Open an item by its
  path alone. Going back restores the list as the reader left it.
- **A5** Use one name across the address, menu, heading and API. An old address
  always leads to its replacement, including links in messages.

A file lives under `/files` regardless of who sent it. A price has its own address
under `/panel/prices`. A model name can contain a stroke. People, settings and activity
records belong under `/panel/people`, `/panel/behaviour` and `/panel/activity`.

## Words

- **W1** Use the reader's language. Keep internal terms, tool identifiers and hashes
  off the page. Give each tool a name in all three languages. If a name is missing,
  say “something this version has no name for” and count a fault.
- **W2** Give each thing one name throughout the web app.

| English | 繁體 | 简体 |
|---|---|---|
| the web app | 網頁版 | 网页版 |
| Health | 運作狀況 | 运行状况 |
| whoever runs Nora | 管理 Nora 的人 | 管理 Nora 的人 |
| group | 群組 | 群组 |
| This Nora | 這個 Nora | 这个 Nora |
| Connect again | 重新連接 | 重新连接 |
| Reflection | 反思 | 反思 |

- **W3** The sample uses invented people and places. Its answers follow the API's
  shapes and value ranges, including opaque ids, tool names as served, a model name
  with a stroke and a name of forty letters.
- **W4** Name a button for the action it performs. A step may say what to scan.

## Tables, lists and cards

- **T1** Use a table for three or more shared values that readers compare or seek.
  Use a list for a name, one line and a state. Reserve cards for pictures,
  document previews and summaries that lead to another page.
- **T2** Use a native table, a caption, column headings with `scope="col"` and
  a row name with `scope="row"`. Keep headings available to screen readers.
- **T3** Declare columns in the panel's shared DataTable, built on the web app's
  table controls and TanStack Table.
- **T4** The first column names the thing in words. Align text left and numbers
  right, with tabular figures and units in headings. Omit mostly empty columns.
  Show at most seven columns. Offer a choice when eight or more are available.
- **T5** Put sort buttons and sort direction in the column headings. Start with
  largest numbers and newest dates. Only a complete list can be sorted locally.
  Nora orders a paged list before dividing it into pages.
- **T6** Show each filter once above the table, the matching count and one Clear action.
- **T7** Keep headings in view while rows scroll.
- **T8** Page by 25 with Newer and Older and keep the place in the address.
  Small complete tables need no paging.
- **T9** Link the row name to its page. Pressing the row opens that same page.
  Keep expansion controls and secondary arrows out of the row.
- **T10** On a phone use the shared Line list with details on the item's page.
  One button opens sorting and filters.

Activity, Connections, rooms in a group, Usage, Prices, Files and the People board
are tables. Threads, Behaviour, Health, This Nora, Set up, You, Settings and the
Music queue are lists. Documents, Pictures and Overview use cards.

## Information

- **I1** Answer in order what happened, to what, what came of it and what the
  reader needs to do. Say explicitly when a reason or outcome is unknown.
- **I2** Begin an item's page with that sentence. Follow with figures. Put tokens
  and calls last, folded away. Activity lists omit cost and tokens.
- **I3** Give different events distinct descriptions.
- **I4** Group repeated failures under one description with a count and starting time.
- **I5** Give figures a comparison and a denominator. Use one total across pages.
- **I6** When restoring a default, state its value.

## Shared page states

- **S1** Show a mark, one word and a reason. Use Works, Slow, Needs you, Down, Off
  or Not checked for current health. Use Done, Partly, Failed, Nothing to do, Running
  or Not known for work. One function names the same fault everywhere.
  Reserve red for matters requiring attention.
- **S2** Within a day show the time of day. Elsewhere use the shared clock.
  Reserve relative times for signs of life and keep them separate from dates.
  Use a time element with a machine-readable instant and reveal the full date
  on hover and touch. Choose a readable duration such as 20 minutes.
- **S3** Use three significant figures and a short unit in prose and cards.
  Give full figures in numerical tables. Name the currency and say “under US$0.01”
  for a positive amount below a cent. Distinguish None and Not known from an
  empty cell labelled “doesn't apply” for screen readers.
- **S4** Explain what belongs on an empty page and how it gets there. Give the
  next step or say there is none. Offer Clear when a search has no matches.
- **S5** Say what cannot be shown, what that means and offer Try again once per cause.
- **S6** Show the page name immediately from the address. After a second, show
  the shape of that page while waiting. Keep existing content during a refresh.
- **S7** Every page has one main landmark and one first-level heading, including
  missing pages and failed reads.
