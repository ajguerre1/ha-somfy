# Releases: ha-somfy

How this project reaches its users (agentic SDLC v3.0, guide §7). Written at adoption; Alvaro decides changes.

- **Environments:** none. Home Assistant installs take the integration from this repo's GitHub releases, through HACS.
- **Method:** a GitHub release. HACS offers the newest one to every install.
- **Change window:** none.
- **Release gate:** none.
- **Tags:** `vYYYY.MM.N`, the Nth release of that month, from this repo's first release on. `custom_components/ha_somfy/manifest.json`'s `version` is the tag without its `v`. The tags from before v3.0, `v0.1.0` to `v0.4.6`, stay in the private archive, `ajguerre1/ha-somfy-archive`; this repo starts with none.
- **The first release** must read as newer than anything HACS has installed, which is at most `0.4.6`, the archive's last release. `2026.12.1` does; check the installs' version before tagging.
- **Monitoring:** nothing runs unattended except `weekly.yml`. It runs the checks on `main` every Monday and opens an issue when they fail.

## Release

1. The agent writes the release notes from the PRs merged since the last tag (`gh pr list --state merged --base main`), calling out any config-entry migration and how to go back from it. The first release's notes cover what changed since `v0.4.6`.
2. The agent opens a release PR that sets `manifest.json`'s `version`. It's critical-lane, so it merges once Alvaro approves.
3. Alvaro tags the merged commit `vYYYY.MM.N` and publishes a GitHub release from that tag, with the notes.

## Roll back

On each install: in HACS, open the integration, choose **Redownload**, pick the previous release, then restart Home Assistant. Until this repo has two releases there is no previous one to pick, since HACS can't reach the archive's: a bad first release is fixed with a new one. Tags are never deleted.
