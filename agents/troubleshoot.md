# LexScope: troubleshooting (for agents)

`P=.venv/bin/python` in the LexScope directory. Start with:

```sh
$P lexscope.py doctor --json                  # problems[], warnings[], info[] with hints
$P lexscope.py status --json
$P lexscope.py mcp-config codex --check --json   # starts the server as configured, lists tools
```

| Symptom | Cause | Fix |
|---|---|---|
| `uv: command not found` | uv not installed or not on PATH | install.md step 1; open a new shell |
| `doctor` problem `python_too_old` | interpreter older than `requires-python` | `uv sync --locked` (uv fetches a managed Python); `uv python install 3.12` if offline sync fails |
| `doctor` problem `sqlite_no_fts5` | Python's SQLite lacks FTS5 | use the uv-managed Python, not a system build |
| `uv sync --offline` fails: not in cache | no wheel cached for this Python | run without `--offline` (network) or pick a cached Python with `--python` |
| Extras disappeared (no vectors) | `uv run` without `--extra` re-synced the env | `uv sync --locked --extra semantic`; then call `.venv/bin/python` directly |
| `error: Run index first` | sample index missing | `$P lexscope.py index` |
| `find` says `Provide --release` | no `data/releases/ACTIVE` | pass `--release DIR` |
| `setup` exit 2 | missing or wrong flag | `error.parameter` names it |
| `setup` exit 4 | no local package (not published yet) | report `plan.unavailable`; nothing else to do now |
| `setup` exit 5 | signature, SHA-256 or SQLite check failed | stop; `setup --verify`, then `setup --repair --package-dir PKGS` with the same package |
| `setup` exit 5, step error `older than the active` | the package is older than the installed one | nothing changed; to go back use `package rollback`, to install it anyway ask the user about `--allow-downgrade` |
| `setup` exit 6 | interrupted | rerun the same command |
| `mcp-config --write` exit 3, `write.code` `unparsable` | client config is not valid TOML/JSON (e.g. JSON with comments) | file untouched; show `mcp.snippet` and let the user add it by hand |
| `write.code` `unsupported_layout` / `unexpected_shape` | entry defined inline, as dotted keys or with sub-tables | file untouched; edit by hand following the snippet |
| `write.code` `changed_meanwhile` | the client rewrote the file during the write | close the client, rerun |
| `check.ok` false | interpreter or paths in the entry moved; dependencies missing | rerun `mcp-config … --write`; `uv sync --locked` |
| Client lists no LexScope tools | client not restarted, or wrong config file | restart; compare `mcp.config_path` with the client's config location |
| Web chat cannot use LexScope | stdio MCP needs a local client with terminal access | use a local client; remote MCP is planned |
| Hybrid search falls back to text | model missing or incompatible with vectors | stderr `embeddings:` gives the reason (MODEL.md); text search still works |

Backups: `<config>.lexscope-backup-<UTC time>` next to the client config. To undo a write, copy the backup over the file (ask the user first).

Windows: use `.venv\Scripts\python.exe`; in the written TOML/JSON, backslashes are escaped. Windows and macOS are not tested here; report exact errors to the user.
