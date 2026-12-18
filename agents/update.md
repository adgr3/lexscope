# LexScope: update (for agents)

`P=.venv/bin/python` in the LexScope directory. Ask the user before each step that downloads or changes files. Updates run only through the CLI; MCP tools never change data.

## Code and dependencies

Git:

```sh
git -C ~/lexscope status --short     # must be empty; otherwise stop and ask
git -C ~/lexscope pull --ff-only
cd ~/lexscope && uv sync --locked    # add the same --extra flags as at install
```

ZIP: download the new *Source code (zip)* as in [install.md](install.md), unpack into a NEW directory (e.g. `~/lexscope-VERSION`), run `uv sync --locked` there and check with `doctor`. With the user's consent move `data/` from the old directory (same disk: a rename, nothing is copied), then rewrite the MCP entry (below), because the paths changed. Keep the old directory until the new one works.

## Acts data

From GitHub Releases (beta: test-signed, `KEY` is the test public key from the release notes; ask the user for it):

```sh
$P lexscope.py setup --dry-run --target data --profile basic --release-tag NEW_TAG --dev --dev-trust-key KEY --non-interactive --json
$P lexscope.py setup --target data --profile basic --release-tag NEW_TAG --release-download --dev --dev-trust-key KEY --non-interactive --json
```

From a local folder with the release files (add `--dev --dev-trust-key KEY` for a test-signed release):

```sh
$P lexscope.py setup --dry-run --target data --profile basic --package-dir PKGS --offline --non-interactive --json
$P lexscope.py setup --target data --profile basic --package-dir PKGS --offline --non-interactive --json
$P lexscope.py setup --verify --target data --json
$P lexscope.py package status --target data --json
$P lexscope.py package rollback --target data --json      # back to the previous release
$P lexscope.py package rollback --target data --to NAME --json   # a given release; NAME as in releases/ACTIVE
```

A newer package makes a new release directory; the previous one stays. Same packages twice: no work (`kept`). Exit 6: rerun the same command to resume. An older package than the active one is refused with exit 5 and changes nothing. After a refused or interrupted update `setup --verify` reports `ok` and search keeps working on the previous release (tested on Linux, N12).

## MCP entry after an update

The entry names a fixed release directory. After a new release is active, write it again (preview first):

```sh
$P lexscope.py mcp-config codex --target data --json
$P lexscope.py mcp-config codex --target data --write --check --json
```

Or add `--mcp codex --mcp-write` to the `setup` command. Unchanged entry: `write.status` is `unchanged`, nothing is written. Restart the client afterwards. If the code moved to a new directory, the entry's `command` and `args` change too; the same command updates them.

## Building a release from sources

Not an update for ordinary users: thousands of requests to ELI, Poppler, optional OCR, hours of work and large disk use. See [SYNC.md](../SYNC.md) (`release build`, `release verify`, `release promote`, `release rollback`). Only with the user's explicit consent.
