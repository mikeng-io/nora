# Nora visual assets

Generated from `visual-assets.json` by `uv run python scripts/visual_assets.py report`.

All tracked repository images and newly declared source artwork are listed, including the portal's art and icons, the README's images and retained screenshots. Her art's masters are in the private nora-assets repository; a copy names its source as `nora-assets:<path>@<commit>`. Build-generated Next images are derived at build time and are not tracked.

Run `check` to verify coverage, source existence, byte fingerprints and the runtime handle; `sync` to rebuild the web app's icons. These commands do not generate new artwork, ingest media, publish profiles or deploy.

Her art here is all rights reserved (LICENSE); MIT covers the rest of the repository.

## Verification boundaries


Status `active` means the file is the current repository input/output; it does not mean deployment or browser acceptance. Per-file visual review remains pending wherever stated below. Consumers distinguish imports, renderer use, processor inputs and documentation references. An app copy never inherits the site's consumers merely because its basename matches.

## Image inventory

| Asset (stable ID in manifest) | Form / role / status | Eyes | Source / recipe | Consumers | Provenance / unchanged reason |
|---|---|---|---|---|---|
| [`portal/icons/apple-touch-icon.png`](../portal/icons/apple-touch-icon.png)<br>ID: `portal.icons.apple-touch-icon` | ui / derivative / active | no-eyes | `assets/nora-emblem.svg`; `app-icons` | `portal/installable.ts (URL /icons/apple-touch-icon.png)` | The clasp emblem (assets/nora-emblem.svg, the canonical mark; docs/design/appearance/identity.md and components.md), rendered by portal/scripts/make-icons.py with rsvg-convert; paper square where a platform forbids transparency. |
| [`portal/icons/icon-192.png`](../portal/icons/icon-192.png)<br>ID: `portal.icons.icon-192` | ui / derivative / active | no-eyes | `assets/nora-emblem.svg`; `app-icons` | `portal/installable.ts (URL /icons/icon-192.png)` | The clasp emblem (assets/nora-emblem.svg, the canonical mark; docs/design/appearance/identity.md and components.md), rendered by portal/scripts/make-icons.py with rsvg-convert; paper square where a platform forbids transparency. |
| [`portal/icons/icon-512.png`](../portal/icons/icon-512.png)<br>ID: `portal.icons.icon-512` | ui / derivative / active | no-eyes | `assets/nora-emblem.svg`; `app-icons` | `portal/installable.ts (URL /icons/icon-512.png)` | The clasp emblem (assets/nora-emblem.svg, the canonical mark; docs/design/appearance/identity.md and components.md), rendered by portal/scripts/make-icons.py with rsvg-convert; paper square where a platform forbids transparency. |
| [`portal/icons/icon-maskable-512.png`](../portal/icons/icon-maskable-512.png)<br>ID: `portal.icons.icon-maskable-512` | ui / derivative / active | no-eyes | `assets/nora-emblem.svg`; `app-icons` | `portal/installable.ts (URL /icons/icon-maskable-512.png)` | The clasp emblem (assets/nora-emblem.svg, the canonical mark; docs/design/appearance/identity.md and components.md), rendered by portal/scripts/make-icons.py with rsvg-convert; paper square where a platform forbids transparency. |
| [`assets/nora-canonical-self.png`](../assets/nora-canonical-self.png)<br>ID: `assets.nora-canonical-self` | mini / derivative / active | mini08 | `nora-assets:assets/nora-canonical-self.png@b97e1939e`; `copy` | `docs/design/appearance/identity.md (explicit path reference)`<br>`scripts/ingest_self_asset.py (explicit path reference)` | 2026-10-26, supplied 2D anime Bauhinia production source; parent inspected artwork PASS. Prompt intent: preserve Mini proportions and option08 eyes, compact broad hair clumps and five-petal clasp, Bauhinia clothing, no audio accessories. Original PNG and metadata retained privately; identifying PNG metadata omitted on import. **PASS, 2026-10-26: parent personally inspected the current 2D Bauhinia production tree in the browser; the evidence is in nora-assets. No 3D model/rig acceptance.** |
| [`assets/cinematic/mini-nora-social-banner.png`](../assets/cinematic/mini-nora-social-banner.png)<br>ID: `assets.cinematic.mini-nora-social-banner` | mini / derivative / active | mini08 | `nora-assets:assets/cinematic/mini-nora-social-banner.png@b97e1939e`; `copy` | `docs/design/appearance/identity.md (cinematic artwork direction)` | Operator accepted 2026-11-02; AI cinematic artwork anchor. Social icon is full-bleed square; platforms own cropping. Existing 3D model retained. No runtime, website or external profile replacement. |
| [`assets/nora-emblem-small.svg`](../assets/nora-emblem-small.svg)<br>ID: `assets.nora-emblem-small` | ui / derivative / active | no-eyes | `nora-assets:assets/nora-emblem-small.svg@e29b4d3c2`; `copy` | `portal/index.html (favicon)`<br>`docs/design/appearance/identity.md (explicit path reference)` | The clasp emblem drawn for 48px and under: the same flower with fuller petals and heavier stamens, so the cut stays open. |
| [`assets/nora-emblem.svg`](../assets/nora-emblem.svg)<br>ID: `assets.nora-emblem` | ui / derivative / active | no-eyes | `nora-assets:assets/nora-emblem.svg@e29b4d3c2`; `copy` | `docs/design/appearance/identity.md (explicit path reference)`<br>`README.md (project mark)`<br>`portal/scripts/make-icons.py (app icons)`<br>`portal/src (the mark, her avatar and her rosette)` | The project's canonical mark, the clasp emblem: her Bauhinia clasp as a crest, one shape in petal with three stamens in one cut, drawn as vector (docs/design/appearance/identity.md). Chosen by the operator from two rendered candidates. |

## Source to derivative outputs

References with recipe `source` are generated artwork, not deterministic copies.


## Identical outputs

Duplicate files remain declared build outputs with a single source.

## Historical video exports

These are retained exports; they can show the prior eye design. No video rerender is part of this image synchronization.

- `voice-lab/tts-cmp/samples/minimax_T2V01_test.mp4`: Historical voice-lab experiment sample; no website, root README or current-export consumer found in repository source. Retained without rerender; external usage unmeasured.
