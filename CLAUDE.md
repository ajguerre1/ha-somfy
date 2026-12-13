@AGENTS.md

# Claude Code specifics
- Superpowers is installed. Use its skills, and when Alvaro asks for a plan, stop after writing the plan.
- The checks are the ones in AGENTS.md. Run them before every commit, and before saying work is done.
- The `somfy-sdn` skill (`.claude/skills/somfy-sdn/`) holds this project's findings on the gateway and the bus. Read it before changing `uai/`, `web.py` or a probe.
- For the live Home Assistant side (entities, error logs, dashboards), use `home-assistant-manager` and the `mcp__home-assistant__*` tools. They cover configuration, not this integration's code.
- `.claude/settings.json` denies Read and Edit on `secrets.local.json`.
