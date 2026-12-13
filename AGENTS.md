# AGENTS.md: ha-somfy

This project follows agentic SDLC v3.0 (`ajguerre1/agentic-sdlc`, `AGENTIC_SDLC.md`). That guide decides anything this file doesn't cover. Where this file is more specific, this file wins.

## Project

- **What it is:** a Home Assistant custom integration for the Somfy Connect UAI+ gateway, which drives Somfy SDN blinds (Sonesse, and Irismo behind Somfy 1811129 bridges) over RS-485, installed through HACS. Domain `ha_somfy`, package `custom_components/ha_somfy/`; the telnet client is vendored in `uai/`, and `web.py` reads what telnet won't. What users see is in `README.md`; the protocol is in `docs/design/feature-uai-protocol.md` and the `somfy-sdn` skill (`.claude/skills/`).
- **Stack:** Python 3.14 in CI (ruff targets `py313`); Home Assistant 2026.8.0 or later (`hacs.json`); ruff; pytest with `pytest-asyncio`, and `pytest-homeassistant-custom-component` for `tests/ha/`; hassfest and the HACS action in CI.
- **Modules:** E (releases, `docs/agentic-sdlc/RELEASES.md`) and P (public repo).
- **Live systems:** the UAI+ gateway on the LAN, over telnet JSON-RPC (TCP 23) and its web interface (port 80), and through it the SDN bus: 49 motors in an occupied home. Home Assistant holds a telnet connection and, when it has the web password, the web session. Agents may read: the query-only probes in `scripts/`, telnet `status` and `group` reads, HTTP GETs. What a read disturbs: the web interface keeps one session, bound to the client's IP, so a probe's login (`password.cgi`) evicts Home Assistant's, and its Irismo open/closed reads fail until it logs in again (and evicts the probe); telnet replies go to every open session, so a probe's replies also land on Home Assistant's connection and any other controller's, which match replies by id alone. Any move, stop, position or group change waits for Alvaro's yes to that write in the session, and afterwards you put back what you found (guide §7). That includes `probe_irismo_stop.py`, and a cover service (`open_cover`, `close_cover`, `stop_cover`, `set_cover_position`) called through Home Assistant, MCP tools included: it moves a motor too. Tests use recorded fixtures (`tests/fixtures/`), a fake gateway on loopback and mocks.

## Checks (run before every PR; CI's `gate` runs the same)

```text
pip install --upgrade ruff pytest pytest-asyncio
ruff check .
ruff format --check .
python -P -m pytest -c pyproject.toml --import-mode=importlib -p no:cacheprovider tests/test_no_site_data.py -v
python -P -m pytest -c pyproject.toml --import-mode=importlib -p no:cacheprovider tests/test_made_up_node_ids.py -v
python -P -m pytest -c pyproject.toml --import-mode=importlib -p no:cacheprovider tests/test_probe_safety.py -v
python -P -m pytest -c pyproject.toml --import-mode=importlib -p no:cacheprovider tests/test_node_ids.py -v
pytest tests/ --ignore=tests/ha
```

The guards run first, each alone, in a process of its own (guide §3): every file that process loads is critical. `-P` and `--import-mode=importlib` keep the checkout's root and the test folders off the front of `sys.path`, and `tests/conftest.py` appends the folders it adds instead of putting them first, so a new file in one of them, such as a `pdb.py`, can't load itself into a guard's process in place of the real module. `-c pyproject.toml` keeps a config file elsewhere, such as `tests/pytest.ini`, from replacing the project's. CI also runs `tests/ha/test_diagnostics.py` that way, before the full suite.

`tests/ha/` imports Home Assistant, which can't be imported on Windows (`homeassistant.runner` imports the POSIX-only `fcntl`), so it runs in CI only (`pip install -r requirements-test.txt`, then `pytest tests/`). CI also checks that `strings.json` and `translations/en.json` are identical, and runs hassfest and HACS validation. In a worktree, `tests/test_no_site_data.py` reads the main checkout's `local/` lists: it must pass, not skip. CI installs the latest ruff, so upgrade yours before trusting it, and run both ruff steps: a clean `check` can hide a `format` failure.

## Lanes

- **Critical** paths are the ones in `.github/CODEOWNERS`: GitHub waits for Alvaro's approval before merging.
- **Routine** is everything else: it merges when CI passes.
- **The agent rule.** Code that acts on a live system, moves money, handles credentials, deletes data or deploys goes under a critical path. Otherwise, add its path to CODEOWNERS in the same PR.

This project's critical paths:
- `uai/`: the telnet client logs in with the gateway's password and builds and sends every command, up, down, stop and move-to, to a motor (`targetID`) or a group (`groupID`); `models.py` turns a group's index into its address and a node's type into the capability that decides whether it gets a position slider. New code that writes to the bus goes there too.
- `cover.py` and `coordinator.py`: the covers send those commands for motors and groups; the coordinator builds the group map they address, applies the capability overrides, and polls the bus and the web interface. There is no `entity.py`: the entities are in `cover.py`.
- `const.py`: the position conversion every move-to passes through, and the poll and web-session limits. `config_flow.py` and `__init__.py`: the gateway's address and its two passwords, the login that validates them, the overrides and poll interval, and where setup hands the credentials to the two clients. `web.py`: the web login, which sends the web password in its URL, and the check that keeps one blind's state off another.
- `diagnostics.py`: `TO_REDACT` keeps the credentials out of a dump that goes into a public issue.
- `scripts/`: the probes reach the real gateway and bus and read `scripts/secrets.local.json`, and `probe_irismo_stop.py` moves a blind; `node_ids.py` and `sanitize_capture.py` keep the real node IDs in `local/` and off the screen, and `site_data.py` is the pre-push check.
- The guards: `.gitignore`, `.githooks/pre-push`, `tests/test_no_site_data.py` and `tests/test_made_up_node_ids.py` keep site data and real node IDs out of this public repo; `tests/test_node_ids.py` keeps the table, `mask()` and the sanitiser honest; `tests/test_probe_safety.py` keeps `probe_uai.py` query-only and `probe_irismo_stop.py` on its one blind; `tests/ha/test_diagnostics.py` keeps the redaction honest. `tests/__init__.py` and `tests/ha/__init__.py` are critical too, because the guards' processes load them.
- `manifest.json` and `hacs.json`: they set the integration's dependencies, its version, and the Home Assistant version it needs.

## Workflow (guide §4)

1. Use one branch and one Orca worktree per task.
2. Write the code and its tests, then run the checks above.
3. Open the PR, using Conventional Commits, with `Closes #n`, the lane and the check output.
4. Run one fix round: fix or answer every review thread, and resolve it. Anything for later becomes an issue labelled `follow-up`.
5. Run `gh pr merge --auto --squash`. If `main` moves on, run `gh pr update-branch`.
6. Clean up once the PR is merged or closed: the branch, the worktree and the scratch (guide §5).

## Never

- Merge by hand, approve a PR, or use admin bypass.
- Force-push, rewrite published history, or delete `main`, `state` or a tag.
- Create a release tag or deploy, except through the release gate with a code Alvaro has just given.
- Act on a live system (guide §7), apart from what **Live systems** allows on the gateway: reads, and a move, stop, position or group change only after Alvaro's yes to that write in the session, then put back.
- Read, print or commit credentials: never open `scripts/secrets.local.json`, `.env` or a raw capture.
- Open, print or quote `local/node-ids.json`, `local/site-terms.txt` or a real node ID. Code and tests may read them at run time; a finding names the file only.
- Paste probe output into a PR, issue or commit. The screen shows made-up IDs, but names come through as the bus has them, and issues and PRs are public too.
- Get around a refusal. Say what was refused, and ask.

## Project notes

- **The capability model is the point.** Irismo motors have no SDN NodeType: behind a 1811129 bridge they do open, close, stop and groups, with no position feedback, and integrations that hardcode `SET_POSITION` give them a dead slider. Features come from each node's reported type, measured with a position probe when the type is unknown. Never reintroduce a hardcoded `supported_features`.
- **The bus.** 40 Sonesse (positional) and 9 Irismo (type `SDN Module`, non-positional) on HW 04.04 / FW 02.03.11. 25 groups, addressed `0101` plus the index in hex; their names come only from `GET /somfy_groups.json`, and group 1 (`010101`) is ALL, a broadcast with no membership. Docs use `192.168.1.50` as a placeholder; the real address is in the config entry and the secrets file.
- **Panel fan-out.** About 48 wall panels follow every state change through the live Home Assistant. Entities write state only when it changed; telnet polls only position-capable motors, and the Irismo are read over the web interface only when a web password is set; the default interval stays 60 s. A chatty coordinator is a regression, not a detail.
- **Movement on hardware** is validated one motor at a time: one Sonesse, then one Irismo, then one group, then the fleet, each with Alvaro's yes. Polarity is Somfy 0 = open, Home Assistant 0 = closed (PROTO-08, confirmed live), and every conversion goes through the two helpers in `const.py`.
- **Credentials.** The gateway's address, telnet user and password, and its separate web password live in the Home Assistant config entry, mirrored for the probes in the gitignored `scripts/secrets.local.json`. Agents never open, print, commit or move that file. The probes read it from their own `scripts/`, so they run from the main checkout; a worktree has none. Home Assistant access, when a task needs it, goes through the machine-wide store, as Alvaro's global `CLAUDE.md` says: load it, never read it.
- **Public repo, no site data.** Names came off a live bus with occupants' first names and the house's layout. Everything is neutral now, `RoomA` to `RoomP` and `wp-NN` for wall panels; never paste a capture in unsanitised or restore a real name. The rename was many-to-one: when sanitising, don't collapse a distinction a test depends on (it hollowed out `test_discovery_uses_the_second_name_read`), and match with `(?<![A-Za-z])token(?![A-Za-z])`. Scope an ambiguous word: `family` is a room here and also appears in "motor family", so a bare term would flag ordinary text. It covers rooms, occupants, dashboards, serial numbers and hostnames too.
- **Node IDs are made up**, `FA0001` upwards. The table from real to made-up is the gitignored `local/node-ids.json`, the main checkout's from a worktree. Every probe that names a node turns it into the real ID through `scripts/node_ids.py` before it touches the bus. Every probe and `compare_names.py` runs under `node_ids.masked_console()`, which passes all it prints through `node_ids.mask()`, so the screen shows made-up IDs only; without the table they stop before anything is sent. What they write to the gitignored `scripts/output/` or `local/` stays raw. `scripts/sanitize_capture.py` swaps a capture's real IDs for made-up ones, giving a new node the next `FA` ID and recording it in the table; it does IDs only. When `local/bus_inventory.json` exists, the inventory tests run on it too, its IDs swapped in memory.
- **The guards.** `tests/test_no_site_data.py` looks for every term of the gitignored `local/site-terms.txt` and every real ID of `local/node-ids.json`, plain and dotted, in every file, whatever its encoding, and skips with "site-data check is off" where neither exists, as in CI. `.githooks/pre-push` checks the message and added lines of each commit a push sends against the same terms, naming commits only, then runs each of the two tests in a process of its own. `tests/test_made_up_node_ids.py` runs everywhere: every 6-hex token must be a made-up ID (`FA0001` to `FA00FF`), a placeholder (`AAAAAA`, `AAA111`), a group ID (`010100` to `01011F`) or a listed non-ID; `node_ids.load_table` refuses a real ID inside those ranges.
- **No runtime dependencies.** `manifest.json` keeps `requirements: []`; `uai/` imports nothing from Home Assistant, which keeps its tests runnable on Windows.
- **The backlog** is `docs/planning/backlog.md`. Review it at the start and the end of a session. IDs are stable and never reused, and an item closes only with evidence.
- **Python 3.14 in CI.** Home Assistant 2026.3 and later need Python 3.14.2; on 3.13, pip quietly resolved Home Assistant 2026.2.3, below `hacs.json`'s 2026.8.0, so `requirements-test.txt` floors `pytest-homeassistant-custom-component` at 0.13.354, which pins Home Assistant 2026.8.0, `hacs.json`'s minimum, and needs Python 3.14. Ruff's `target-version` stays `py313`.
- **The weekly run can stop.** GitHub turns off a public repo's scheduled workflows after 60 days without activity. When `weekly.yml` shows as disabled, turn it back on with `gh workflow enable weekly.yml`.
