# LexScope: update (for agents)

`P` is the installation's private Python, `C` the code folder, `D` the data target. The install instruction (agents/install.md, annex) sets them per system: `L` is `%LOCALAPPDATA%\LexScope`, `~/Library/Application Support/LexScope` or `~/.local/share/lexscope`, `C=L/lexscope-VERSION`, `D=L/data` (`~/lexscope/data` for an install that began with beta.1). Ask the user before each step that downloads or changes files. Updates run only through the CLI; MCP tools never change data.

## Code and dependencies

A new code version is a new folder `L/lexscope-VERSION` next to the old one: download its source ZIP and `.sha256` from the release, check the sum, unpack into `L`, run its bootstrap with `--target D` (`-Target` in PowerShell), check with `package source-verify` (agents/install.md, steps D and E). The data target stays where it is; nothing is moved or copied. Then rewrite the MCP entry from the new folder (below). Keep the old folder until the new one works; `uninstall` later removes old LexScope code folders only through its final command.

Git checkout: `git pull --ff-only` and the bootstrap of that checkout, the data target unchanged.

### From beta.1

beta.1 kept code in `~/lexscope` and data in `~/lexscope/data`. The annex variables detect this and keep `D=~/lexscope/data`. Steps: new code into `L/lexscope-0.1.0-beta.2`, bootstrap with `--target ~/lexscope/data`, `setup --target ~/lexscope/data --release-tag v0.1.0-beta.2 --release-download ...` (plan: acts and findings `keep`, nothing downloaded, ACTIVE unchanged), then `mcp-config CLIENT --target ~/lexscope/data --write --check`: the beta.1 entry with `--release` (`clients` flags it `fixed_release`) is replaced, not duplicated. Verified on Linux in a temporary HOME.

## Acts data

From GitHub Releases (beta: test-signed, `KEY` is the test public key printed in agents/install.md, annex B; compare it with the release notes):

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

A newer package makes a new release directory; the previous one stays. Same packages twice: no work (`kept`). Exit 6: rerun the same command to resume. An older package than the active one is refused with exit 5 and changes nothing. After a refused or interrupted update `setup --verify` reports `ok` and search keeps working on the previous release (tested on Linux, N12).

## MCP entry after an update

The entry runs `P C/lexscope.py --target D mcp`; the server resolves `D/releases/ACTIVE` at every start. A data update needs no change to the entry (restart the client so a running server picks up the new release). A new code folder does: preview, then write with the user's consent:

```sh
$P "$C/lexscope.py" mcp-config codex --target "$D" --json
$P "$C/lexscope.py" mcp-config codex --target "$D" --write --check --json
```

Or add `--mcp codex --mcp-write` to the `setup` command. Unchanged entry: `write.status` is `unchanged`. An existing LexScope entry under another name is updated in place; a foreign server named `lexscope` is refused (`name_taken`). Run `selftest --target "$D" --json` afterwards and say separately that the app shows the tools only after a restart.

## Building a release from sources

Not an update for ordinary users: thousands of requests to ELI, Poppler, optional OCR, hours of work and large disk use. See [SYNC.md](../SYNC.md) (`release build`, `release verify`, `release promote`, `release rollback`). Only with the user's explicit consent.
