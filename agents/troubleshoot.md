# LexScope: troubleshooting (for agents)

`P`, `C`, `D` as in agents/install.md (annex): private Python, code folder, data target. Start with:

```sh
$P "$C/lexscope.py" doctor --target "$D" --json      # problems[], warnings[], info[] with hints
$P "$C/lexscope.py" selftest --target "$D" --json    # CLI and a real MCP stdio session
$P "$C/lexscope.py" clients --target "$D" --json     # client configs and LexScope entries with problems
$P "$C/lexscope.py" mcp-config codex --target "$D" --check --json   # starts the server as configured
```

| Symptom | Cause | Fix |
|---|---|---|
| bootstrap exit 3 / 1 | platform, disk, network or missing tool | follow `error.hint`; exit 6: rerun the same command |
| `doctor` problem `python_too_old` | interpreter older than `requires-python` | `uv sync --locked` (uv fetches a managed Python); `uv python install 3.12` if offline sync fails |
| `doctor` problem `sqlite_no_fts5` | Python's SQLite lacks FTS5 | use the uv-managed Python, not a system build |
| `uv sync --offline` fails: not in cache | no wheel cached for this Python | run without `--offline` (network) or pick a cached Python with `--python` |
| Extras disappeared (no numpy) | `uv run` or `uv sync` without `--extra` re-synced the env | rerun the bootstrap with `--semantic`; then call `P` directly |
| `error: Run index first` | sample index missing | `$P lexscope.py index` |
| `find` says `Provide --release` | no `--target` and no `data/releases/ACTIVE` next to the code | pass `--target D` before the command |
| `semantic_unavailable` warning | numpy missing in `.venv` | rerun the bootstrap with `--semantic` (`-Semantic`) |
| `clients` shows `fixed_release` | a beta.1 entry pinned to a release folder | `mcp-config CLIENT --target D --write` replaces it |
| `uninstall` `uninstall_locked` (Windows) | a client keeps `python.exe` or a file open | close the AI apps, rerun `uninstall --yes`, then the `finish` command |
| `setup` exit 2 | missing or wrong flag | `error.parameter` names it |
| `setup` exit 4 | no local package (not published yet) | report `plan.unavailable`; nothing else to do now |
| `setup` exit 5 | signature, SHA-256 or SQLite check failed | stop; `setup --verify`, then `setup --repair --package-dir PKGS` with the same package |
| `setup` exit 5, step error `older than the active` | the package is older than the installed one | nothing changed; to go back use `package rollback`, to install it anyway ask the user about `--allow-downgrade` |
| `setup` exit 6 | interrupted | rerun the same command |
| `mcp-config --write` exit 3, `write.code` `unparsable` | client config is not valid TOML/JSON (e.g. JSON with comments) | file untouched; show `mcp.snippet` and let the user add it by hand |
| `write.code` `unsupported_layout` / `unexpected_shape` | entry defined inline, as dotted keys or with sub-tables | file untouched; edit by hand following the snippet |
| `write.code` `changed_meanwhile` | the client rewrote the file during the write | close the client, rerun |
| `check.ok` false | interpreter or paths in the entry moved; dependencies missing | rerun the bootstrap, then `mcp-config CLIENT --target D --write` |
| Client lists no LexScope tools | client not restarted, or wrong config file | restart; compare `mcp.config_path` with the client's config location |
| Web chat cannot use LexScope | stdio MCP needs a local client with terminal access | use a local client (Codex, Claude Code, Antigravity); a terminal check (`selftest`) proves the server, not visibility in the app |
| `update --check` error `rate_limited` | GitHub allows 60 anonymous API requests per hour | try later with the same command; nothing changed |
| `update` exit 6 or status `update_incomplete` | update interrupted | rerun `update --target D --yes`; it resumes |
| `update` warning with `mcp_fix` | a client entry points at another code folder | run the `mcp_fix` command after consent, restart the app |
| `sync` exit 8 | eli.gov.pl unreachable or refusing | nothing changed, offline search works; retry later |
| `sync` exit 4 | some documents failed (`retry`) | the overlay is active; rerun `sync --yes` later |
| `sync` exit 3 | no installation in `--target`, or another sync holds the lock | check `--target`; wait for the other run |
| `sync` exit 5 | the new overlay generation failed validation | the previous generation stays active; report it; `sync --rollback` if needed |
| Hybrid search falls back to text | model missing or incompatible with vectors | stderr `embeddings:` gives the reason (MODEL.md); text search still works |

Backups: `<config>.lexscope-backup-<UTC time>` next to the client config. To undo a write, copy the backup over the file (ask the user first).

Windows: use `.venv\Scripts\python.exe`; in the written TOML/JSON, backslashes are escaped. Windows and macOS are not tested here; report exact errors to the user.
