---
class: design
subject: plugins, the operator-installed packages that add sources and actions to a region-neutral core
owns:
  - plugin: "an operator-installed package that contributes tools, with their source adapters, configuration, authored skills and evaluation cases, to the one registry"
  - core: "the tools every installation carries; region-, city- and provider-specific sources are never core"
area: agent
links:
  - {to: docs/design/agent/tools.md, rel: uses}
  - {to: docs/design/agent/skills.md, rel: uses}
  - {to: docs/design/cognition/emergence.md, rel: uses}
---

# Plugins

Nora's core is region-neutral: any installation, anywhere, carries it. What
only some installations need — one city's transit, weather service, parking
feeds or government geocoder — is a **plugin** the operator installs.

## What a plugin contributes

| part | joins |
|---|---|
| **tools**, each with its behaviour declaration | the one [registry](tools.md#the-registry-the-permit-and-the-surface) |
| **source adapters**, behind its tools or for a core port the operator selects, such as a regional geocoder | the tool's or port's own bounded operation |
| **fixed data about its region**, such as its railway lines with their stations | the core reader that knows only the shape of it, such as the [map read](../location/README.md#the-map-read) |
| **a configuration section** | operator configuration, validated before a process starts |
| **authored skills** for its domain | the [skill catalogue](skills.md), as the operator's own |
| **evaluation cases** for its tools | the evaluation suite, run only where the plugin is installed |

A plugin never adds a stage, a loop, a store, an occasion, a prompt section or
a guard. It adds sources, fixed data and actions, which is what a tool or a port's adapter
already is, so
[emergence](../cognition/emergence.md) holds: the cognition that uses a
plugin's readings is the same generic loop that uses every other tool.

## Rules

- **Installed is the operator's act.** A plugin is code the operator chose to
  run; a message, a learned skill or a tool result never installs, enables or
  names one into existence.
- **Absent is not unavailable.** A plugin that is not installed contributes no
  tool, and the surface never advertises one. An installed plugin whose source
  fails answers `unavailable`, like any tool.
- **Same contract, no bypass.** A plugin's tools are admitted by the same
  permit, answer in the same [three states](tools.md#results), carry their
  source and age, and pass the same egress guards and outside-query rules. A
  plugin cannot widen a permit, read another unit or skip a guard.
- **Configuration fails closed.** A plugin section that does not validate
  stops the process; a plugin cannot start half-configured.
- **Names are unique.** A tool or authored skill name a plugin shares with core
  or another plugin stops the process; nothing is shadowed by load order.
- **Core names no plugin.** Core code, doctrine and core skills never mention
  a plugin's tools; a plugin's skills may name core tools.
- **Learned, not installed, is Nora's route.** Nora never writes or installs a
  plugin. What she can learn on her own is a [learned skill](skills.md) over
  tools already admitted; the operator may later turn a proven one into an
  authored skill or a plugin.

## Why

- **Plugins, not core flags,** because region code carried by every
  installation is dead weight and a disclosure of who it was built for, and a
  flag left off still has to be tested and read.
- **Plugins, not only skills on the open web,** because a live structured feed
  answers exactly, with its own timestamp, where a page fetch answers
  approximately; a plugin keeps that exactness for the installations that
  want it.
- **No cognitive extension point** because a plugin stage, store or prompt
  section would be a second path past the registry, the permit and the guards.
