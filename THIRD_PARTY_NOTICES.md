# Third-party notices

Work included in this repository that originates elsewhere, with the notices
its licence requires retained.

Nothing here is a dependency — `pyproject.toml` is where those live. This file
covers material **copied into the tree**, which is a different obligation: a
dependency carries its own licence with it, and a copy does not.

---

## graphiti-core — entity-resolution prompt

> **REMOVED FROM THE TREE 2026-09-08.** The file below was deleted with the
> knowledge tier (issue #115, commit `ea165f57`), so nothing in the current
> working tree carries this material. **The notice is retained, not deleted:**
> the obligation attached to the versions that shipped it — V4 among them — and
> a licence record for a released artifact does not stop being true because the
> next release drops the file. Delete this section only if every release
> carrying it is itself withdrawn.

**Used in:** `nora/dreamer/objectives/fact-entity-resolution.md` (deleted
2026-09-08; resolves in git history only)

**Source:** `graphiti_core/prompts/dedupe_nodes.py` from
<https://github.com/getzep/graphiti>, read at `main` on 2026-08-28 (225 lines).

**Licence:** Apache License 2.0

```
Copyright 2024, Zep Software, Inc.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
```

### What was taken, and what was not

**Taken: the prompt's reasoning and its four worked examples.** That is the
load-bearing part and it is corpus-independent —
`docs/design/cognition/loop.md` «Citations, links and search»: `NYC`/`New York
City` (an abbreviation), `Java` the language against `Java` the island (one
name, two real-world things), `Marco's car`/`Marco's vehicle` (a synonym with
the same possessor), and `Sam`/`Sam` (the same person referred to again). Three
of the four are this room's hard cases exactly, and no corpus we have would
have produced better ones.

Taken with it: the instruction that entities are duplicates only when they
refer to *the same real-world object or concept*, the two explicit
never-mark-as-duplicate conditions, and — the part that matters most — **the
"or you are unsure" branch**, already written into the upstream wording as a default-to-split.

**NOT taken: `dedup_helpers.py`, the matcher.** Deliberately, and the reason is
measured rather than argued: its fuzzy path is ASCII-only —
non-ASCII normalises to the empty string and `_jaccard_similarity(∅, ∅)`
returns 1.0 — and its `_FUZZY_JACCARD_THRESHOLD` of 0.9 misses `Big
Walk`/`Big Walks` at 0.833. Our candidate query is our own.

**NOT taken: the file itself.** No source file was copied. The prompt was
re-authored as an objective in this repo's own format, because two things about
upstream's shape do not survive contact with this system:

1. Upstream's `node_list` prompt echoes **UUIDs**. `nora.agent.dream_screen`
   drops any envelope item carrying an identifier, so an adaptor built on that
   shape would fail silently while its counters looked healthy. Our version
   uses ordinal handles throughout, which upstream's `node` prompt already does
   with its integer `candidate_id`.
2. The objective carries this repo's frontmatter, its refusal discipline, and
   its own return contract.

### The reversal condition

There is no graded corpus for this room, so **we cannot
currently tell whether this prompt beats one we write.** Adopting it is a
judgement about its worked examples, not a measurement. When the corpus exists,
measure both; if ours wins, this notice stays only as long as any of the
wording does.

---

## OpenStreetMap — the MTR's railway lines

**Used in:** `plugins/hk/nora_hk/transit/rail_lines.json`, the Hong Kong plugin's railway lines:
the shape of each line's track, thinned to 12 m, and the names and positions of its stations.
`plugins/hk/scripts/rail_lines.py` rebuilds it.

**Licence:** Open Database License 1.0 (<https://opendatacommons.org/licenses/odbl/1-0/>). The file
is a database derived from OpenStreetMap and stays under that licence, whatever licence the rest of
the repository has.

```
© OpenStreetMap contributors (https://www.openstreetmap.org/copyright)
```

## Noto Sans HK and three.js — the portal

**Used in:** the portal's Chinese text, Noto Sans HK from
`@fontsource-variable/noto-sans-hk` 5.3.0 (<https://github.com/google/fonts>,
`ofl/notosanshk/`), and Mini Nora's 3D stage (`app/src/components/mini-nora/`),
`three` 0.185.0 (<https://github.com/mrdoob/three.js>), both bundled into the
portal's build.

**Licences:** SIL Open Font License, Version 1.1 (<https://openfontlicense.org>)
for Noto Sans HK; MIT for three.js.

```
(c) 2014-2021 Adobe (http://www.adobe.com/), with Reserved Font Name 'Source'.
Copyright © 2010-2026 three.js authors
```

## Inter and JetBrains Mono — portal fonts

**Used in:** `app/src/fonts/inter-latin-opsz.woff2` and
`app/src/fonts/jetbrains-mono-latin.woff2` (vendored Latin subsets).

**Sources:** [Inter](https://github.com/rsms/inter) and
[JetBrains Mono](https://github.com/JetBrains/JetBrainsMono), distributed through
Fontsource. Both are licensed under SIL Open Font License 1.1. The subset font
files retain their upstream copyright/name records. Complete notices follow.

### Inter

```text
Copyright 2016 The Inter Project Authors (https://github.com/rsms/inter)

This Font Software is licensed under the SIL Open Font License, Version 1.1.
This license is copied below, and is also available with a FAQ at:
https://scripts.sil.org/OFL


-----------------------------------------------------------
SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007
-----------------------------------------------------------

PREAMBLE
The goals of the Open Font License (OFL) are to stimulate worldwide
development of collaborative font projects, to support the font creation
efforts of academic and linguistic communities, and to provide a free and
open framework in which fonts may be shared and improved in partnership
with others.

The OFL allows the licensed fonts to be used, studied, modified and
redistributed freely as long as they are not sold by themselves. The
fonts, including any derivative works, can be bundled, embedded,
redistributed and/or sold with any software provided that any reserved
names are not used by derivative works. The fonts and derivatives,
however, cannot be released under any other type of license. The
requirement for fonts to remain under this license does not apply
to any document created using the fonts or their derivatives.

DEFINITIONS
"Font Software" refers to the set of files released by the Copyright
Holder(s) under this license and clearly marked as such. This may
include source files, build scripts and documentation.

"Reserved Font Name" refers to any names specified as such after the
copyright statement(s).

"Original Version" refers to the collection of Font Software components as
distributed by the Copyright Holder(s).

"Modified Version" refers to any derivative made by adding to, deleting,
or substituting -- in part or in whole -- any of the components of the
Original Version, by changing formats or by porting the Font Software to a
new environment.

"Author" refers to any designer, engineer, programmer, technical
writer or other person who contributed to the Font Software.

PERMISSION & CONDITIONS
Permission is hereby granted, free of charge, to any person obtaining
a copy of the Font Software, to use, study, copy, merge, embed, modify,
redistribute, and sell modified and unmodified copies of the Font
Software, subject to the following conditions:

1) Neither the Font Software nor any of its individual components,
in Original or Modified Versions, may be sold by itself.

2) Original or Modified Versions of the Font Software may be bundled,
redistributed and/or sold with any software, provided that each copy
contains the above copyright notice and this license. These can be
included either as stand-alone text files, human-readable headers or
in the appropriate machine-readable metadata fields within text or
binary files as long as those fields can be easily viewed by the user.

3) No Modified Version of the Font Software may use the Reserved Font
Name(s) unless explicit written permission is granted by the corresponding
Copyright Holder. This restriction only applies to the primary font name as
presented to the users.

4) The name(s) of the Copyright Holder(s) or the Author(s) of the Font
Software shall not be used to promote, endorse or advertise any
Modified Version, except to acknowledge the contribution(s) of the
Copyright Holder(s) and the Author(s) or with their explicit written
permission.

5) The Font Software, modified or unmodified, in part or in whole,
must be distributed entirely under this license, and must not be
distributed under any other license. The requirement for fonts to
remain under this license does not apply to any document created
using the Font Software.

TERMINATION
This license becomes null and void if any of the above conditions are
not met.

DISCLAIMER
THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL THE
COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
INCLUDING ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL
DAMAGES, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF THE USE OR INABILITY TO USE THE FONT SOFTWARE OR FROM
OTHER DEALINGS IN THE FONT SOFTWARE.
```

### JetBrains Mono

```text
Copyright 2020 The JetBrains Mono Project Authors (https://github.com/JetBrains/JetBrainsMono)

This Font Software is licensed under the SIL Open Font License, Version 1.1.

This license is copied below, and is also available with a FAQ at: https://scripts.sil.org/OFL


-----------------------------------------------------------
SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007
-----------------------------------------------------------

PREAMBLE
The goals of the Open Font License (OFL) are to stimulate worldwide
development of collaborative font projects, to support the font creation
efforts of academic and linguistic communities, and to provide a free and
open framework in which fonts may be shared and improved in partnership
with others.

The OFL allows the licensed fonts to be used, studied, modified and
redistributed freely as long as they are not sold by themselves. The
fonts, including any derivative works, can be bundled, embedded,
redistributed and/or sold with any software provided that any reserved
names are not used by derivative works. The fonts and derivatives,
however, cannot be released under any other type of license. The
requirement for fonts to remain under this license does not apply
to any document created using the fonts or their derivatives.

DEFINITIONS
"Font Software" refers to the set of files released by the Copyright
Holder(s) under this license and clearly marked as such. This may
include source files, build scripts and documentation.

"Reserved Font Name" refers to any names specified as such after the
copyright statement(s).

"Original Version" refers to the collection of Font Software components as
distributed by the Copyright Holder(s).

"Modified Version" refers to any derivative made by adding to, deleting,
or substituting -- in part or in whole -- any of the components of the
Original Version, by changing formats or by porting the Font Software to a
new environment.

"Author" refers to any designer, engineer, programmer, technical
writer or other person who contributed to the Font Software.

PERMISSION & CONDITIONS
Permission is hereby granted, free of charge, to any person obtaining
a copy of the Font Software, to use, study, copy, merge, embed, modify,
redistribute, and sell modified and unmodified copies of the Font
Software, subject to the following conditions:

1) Neither the Font Software nor any of its individual components,
in Original or Modified Versions, may be sold by itself.

2) Original or Modified Versions of the Font Software may be bundled,
redistributed and/or sold with any software, provided that each copy
contains the above copyright notice and this license. These can be
included either as stand-alone text files, human-readable headers or
in the appropriate machine-readable metadata fields within text or
binary files as long as those fields can be easily viewed by the user.

3) No Modified Version of the Font Software may use the Reserved Font
Name(s) unless explicit written permission is granted by the corresponding
Copyright Holder. This restriction only applies to the primary font name as
presented to the users.

4) The name(s) of the Copyright Holder(s) or the Author(s) of the Font
Software shall not be used to promote, endorse or advertise any
Modified Version, except to acknowledge the contribution(s) of the
Copyright Holder(s) and the Author(s) or with their explicit written
permission.

5) The Font Software, modified or unmodified, in part or in whole,
must be distributed entirely under this license, and must not be
distributed under any other license. The requirement for fonts to
remain under this license does not apply to any document created
using the Font Software.

TERMINATION
This license becomes null and void if any of the above conditions are
not met.

DISCLAIMER
THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL THE
COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
INCLUDING ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL
DAMAGES, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF THE USE OR INABILITY TO USE THE FONT SOFTWARE OR FROM
OTHER DEALINGS IN THE FONT SOFTWARE.
```
