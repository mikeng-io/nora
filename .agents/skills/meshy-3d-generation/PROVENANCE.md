# Upstream provenance

Source: https://github.com/meshy-dev/meshy-3d-agent/tree/92ffd747638284f6ccdf419d764e6f14753ec298/skills/meshy-3d-generation

Commit: `92ffd747638284f6ccdf419d764e6f14753ec298`; release: 0.7.0. Installed with the Codex skill-installer helper in project scope.

Local adaptations:

- Removed the single `license: MIT` YAML frontmatter line from `SKILL.md` to conform to Nora's agent-skill metadata check.
- This project does not ship the upstream `meshy-3d-printing` skill, so the printing hand-off in the `SKILL.md` description and in `references/pipelines.md` applies only where that skill is installed, and printing is otherwise reported as unsupported.

The rest of the instruction body and the other three reference files are byte-identical to upstream.

License: MIT. `LICENSE` is copied verbatim from the upstream repository root and retains its copyright and permission notice. `LICENSE` and this provenance note are local attribution additions.
