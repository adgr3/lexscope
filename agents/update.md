# LexScope: update and law sync (for agents)

Secondary reference. The primary instruction is [install.md](install.md) (served as https://mkardas.com/prawo.md): one address for install, program update and law sync, steps 7–10 and annex C, N and O. This page says the same in English with less detail; when they differ, install.md wins.

`P` is the installation's private Python, `C` the code folder, `D` the data target. The annex sets them per system: `L` is `%LOCALAPPDATA%\LexScope`, `~/Library/Application Support/LexScope` or `~/.local/share/lexscope`, `C=L/lexscope-VERSION`, `D=L/data` (`~/lexscope/data` for an install that began with beta.1). Updates and syncs run only through the CLI, after the user's consent; MCP tools never change data.

## Which installation is this (annex C)

| Found | Meaning | Next |
|---|---|---|
| no `D/releases/ACTIVE` | not installed | install (annex D–H) |
| `D/releases/ACTIVE` and `C/.venv` of the page's version | beta.3 or newer | `update --check` (below) |
| data, no code of the page's version, a newer `lexscope-*` folder | newer than the page | set `C` to that folder, `update --check` |
| data, no code of the page's version, `L/lexscope-0.1.0-beta.4` or `L/lexscope-0.1.0-beta.3` | beta.4 or beta.3, has `update` | set `C` to the newer of these folders, `update --check` |
| data, `L/lexscope-0.1.0-beta.2` or `D=~/lexscope/data` (beta.1) | older code without `update` | annex D, E, F, H, G with the page's tag |

## Program update, beta.3 and later

```sh
$P "$C/lexscope.py" update --check --target "$D" --json      # newest release on GitHub (prereleases included); changes nothing
$P "$C/lexscope.py" update --target "$D" --json              # plan; also warnings/mcp_fix when a client entry points at another code folder
$P "$C/lexscope.py" update --target "$D" --yes --json        # the update, after consent
```

`--check` statuses: `up_to_date` (nothing to download; run the plan line for stale entries, then `selftest`), `update_available` (ask with `ask_user`), `update_incomplete` (the same `--yes` resumes), `newer_installed`, `no_release`. `--yes` downloads the source ZIP into `L`, checks its SHA-256 against the release manifest signed with the key pinned in `tools/version.py` before unpacking, unpacks to `L/lexscope-NEW`, runs the new folder's bootstrap (numpy kept when the installation uses semantic small), `package source-verify`, `setup --release-tag NEW` (unchanged data packages are kept), `mcp-config CLIENT --write --check` for every client entry of this installation (replaced in place, backup, no duplicates) and `selftest`. Every step runs from the new folder. Result: `status: updated`, `old_version`, `new_version`, `steps`, `kept`, `restart` (tell the user which app to restart) and `cleanup` (removes the old folder later, only after the new version works in the app; never `uninstall`). Errors: exit 5 integrity (stop), 6 interrupted (rerun), `rate_limited` (GitHub allows 60 anonymous requests per hour), `git_checkout` (use `git pull --ff-only` and the checkout's bootstrap).

## Program update from beta.1 and beta.2

These versions have no `update` command. Follow install.md annex D (download and check the page's source ZIP into `L`), E (bootstrap with `--target D`, then `package source-verify`), F (`setup` with the page's tag: acts and findings show `keep` when unchanged; the semantic choice and settings stay; setup records the program version), H (`clients`, then `mcp-config CLIENT --target D --write --check` for each client that already has a LexScope entry: the old entry, including a beta.1 `--release` entry flagged `fixed_release`, is replaced, not duplicated) and G (`selftest`). One consent covers all of it. The old code folder stays. From then on `update` is available. The same path from beta.1 to beta.2 was verified on Linux in a temporary HOME; test_update covers `update` on beta.1 and beta.2 layouts.

## Law sync from ELI

```sh
$P "$C/lexscope.py" sync --status --target "$D" --json      # base release date, last sync, last check; no network
$P "$C/lexscope.py" sync --check --target "$D" --json       # changes in ELI since the last sync; local data unchanged
$P "$C/lexscope.py" sync --dry-run --target "$D" --json     # plan: documents, estimated bytes and seconds
$P "$C/lexscope.py" sync --target "$D" --yes --json         # the sync, after consent
$P "$C/lexscope.py" sync --rollback --target "$D" --json    # previous overlay generation
```

The overlay lives in `D/sync`; the signed release under `D/releases` is never written. Ask before `--yes` with the numbers of `--dry-run` (first sync after install about 100 MB and a minute in the test, later ones usually a few to tens of MB). Exit codes: 0 ok, 3 no installation or another sync running, 4 partial (rerun later), 5 the new generation failed validation (the previous one stays), 6 interrupted (rerun, cached files are reused), 8 eli.gov.pl unreachable (nothing changed, offline search works). Report base date vs last sync vs last check; say that an amending act does not consolidate the amended act's text (`amended_local_acts`), name `awaiting_text` and `needs_ocr` items, and never claim legal currency. Without a terminal an agent can only call MCP `check_law_changes` and must say that the download needs an agent with terminal access.

## Data packages without a new program

From GitHub Releases (beta: test-signed; the key is printed in install.md, annex B):

```sh
$P "$C/lexscope.py" setup --dry-run --target "$D" --profile basic --release-tag NEW_TAG --dev --dev-trust-key KEY --non-interactive --json
$P "$C/lexscope.py" setup --target "$D" --profile basic --release-tag NEW_TAG --release-download --dev --dev-trust-key KEY --non-interactive --json
```

From a local folder with the release files (add `--dev --dev-trust-key KEY` for a test-signed release):

```sh
$P "$C/lexscope.py" setup --dry-run --target "$D" --profile basic --package-dir PKGS --offline --non-interactive --json
$P "$C/lexscope.py" setup --target "$D" --profile basic --package-dir PKGS --offline --non-interactive --json
$P "$C/lexscope.py" setup --verify --target "$D" --json
$P "$C/lexscope.py" package status --target "$D" --json
$P "$C/lexscope.py" package rollback --target "$D" --json      # back to the previous release
$P "$C/lexscope.py" package rollback --target "$D" --to NAME --json   # a given release; NAME as in releases/ACTIVE
```

A newer package makes a new release directory; the previous one stays. Same packages twice: no work (`kept`). Exit 6: rerun the same command to resume. An older package than the active one is refused with exit 5 and changes nothing. After a refused or interrupted update `setup --verify` reports `ok` and search keeps working on the previous release (tested on Linux, N12). A sync overlay built on an older base keeps only the entries the new base does not already have.

## MCP entry after an update

The entry runs `P C/lexscope.py --target D mcp`; the server resolves `D/releases/ACTIVE` and `D/sync/ACTIVE` at every start. A data update or a sync needs no change to the entry (start a new session or restart the client so a running server sees it). A new code folder does; `update` rewrites the entries itself. By hand: preview, then write with the user's consent:

```sh
$P "$C/lexscope.py" mcp-config codex --target "$D" --json
$P "$C/lexscope.py" mcp-config codex --target "$D" --write --check --json
```

Unchanged entry: `write.status` is `unchanged`. An existing LexScope entry under another name is updated in place; a foreign server named `lexscope` is refused (`name_taken`). Run `selftest --target "$D" --json` afterwards and say separately that the app shows the tools only after a restart.

## Building a release from sources

Not an update for ordinary users: thousands of requests to ELI, Poppler, optional OCR, hours of work and large disk use. See [SYNC.md](../SYNC.md) (developer build: `release build`, `release verify`, `release promote`, `release rollback`). Only with the user's explicit consent.
