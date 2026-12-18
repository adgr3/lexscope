# LexScope w klientach MCP: Codex, Claude Desktop, Antigravity

Serwer MCP LexScope działa lokalnie przez stdio i tylko czyta. Klient (Codex, Claude Desktop, Antigravity, Claude Code) uruchamia go jako proces na Twoim komputerze. Zwykły czat w przeglądarce nie ma do niego dostępu.

Wpis w konfiguracji klienta zawiera trzy ścieżki bezwzględne: interpreter Pythona z `.venv`, plik `lexscope.py` i katalog aktywnego wydania (`--release`). Nie ma w nim zmiennych środowiskowych ani sekretów. Najprościej wygenerować go poleceniem `mcp-config`, które zna te ścieżki.

W przykładach `P` oznacza interpreter projektu. Na Linuksie i macOS to `.venv/bin/python`, w Windows `.venv\Scripts\python.exe`. Polecenia uruchamiasz w katalogu LexScope po instalacji danych (`setup --target data`, [INSTALL.md](../INSTALL.md)).

## Szybko: podgląd, zapis, sprawdzenie

```sh
$P lexscope.py mcp-config codex            # podgląd: wpis i plik, nic nie zapisuje
$P lexscope.py mcp-config codex --write    # dopisuje wpis do domyślnego pliku klienta
$P lexscope.py mcp-config codex --check    # uruchamia serwer jak klient i liczy narzędzia
```

Zamiast `codex` podaj `claude-desktop`, `antigravity`, `claude` (Claude Code) albo `generic` (dowolny klient stdio, tylko z jawnym plikiem). Inny plik wskażesz przez `--write PLIK` albo `--config PLIK`. Z `--json` wynik to jeden obiekt JSON.

`--write` nie nadpisuje innych serwerów ani ustawień:

- zmienia wyłącznie wpis `lexscope` (w istniejącym wpisie tylko `command` i `args`, inne jego klucze zostają);
- przed zmianą robi kopię `<plik>.lexscope-backup-<czas UTC>` w tym samym katalogu;
- zapisuje do pliku tymczasowego i podmienia plik atomowo;
- odmawia zapisu (kod 3, plik bez zmian), gdy plik nie jest poprawnym JSON lub TOML, np. JSON z komentarzami albo przecinkiem na końcu listy;
- przy drugim uruchomieniu z tym samym wpisem nic nie zmienia (`unchanged`).

Po zapisie uruchom klienta ponownie. Wpis wskazuje konkretny katalog wydania, więc po aktualizacji danych powtórz `mcp-config KLIENT --write`.

Weryfikacja w kliencie: zapytaj „Co mówi art. 1 Konstytucji?”. Asystent powinien wywołać `find_units`, a potem `get_unit` i zacytować tekst z adresem `https://eli.gov.pl/eli/DU/1997/483/ogl`.

## Codex (CLI, IDE, aplikacja)

| System | Plik |
|---|---|
| Linux, macOS | `~/.codex/config.toml` |
| Windows | `%USERPROFILE%\.codex\config.toml` |

Gdy ustawiono `CODEX_HOME`, plik to `$CODEX_HOME/config.toml`. Codex czyta też `.codex/config.toml` w zaufanym projekcie. `mcp-config codex` zapisuje plik globalny.

Wpis TOML (Linux, przykładowe ścieżki):

```toml
[mcp_servers.lexscope]
command = "/path/to/lexscope/.venv/bin/python"
args = ["/path/to/lexscope/lexscope.py", "--release", "/path/to/lexscope/data/releases/pkg-…", "mcp"]
```

Windows. W TOML ukośnik wsteczny w cudzysłowie podwajasz albo używasz apostrofów (literał bez znaków ucieczki):

```toml
[mcp_servers.lexscope]
command = 'C:\lexscope\.venv\Scripts\python.exe'
args = ['C:\lexscope\lexscope.py', '--release', 'C:\lexscope\data\releases\pkg-…', 'mcp']
```

Ręcznie: dopisz tabelę `[mcp_servers.lexscope]` na końcu pliku. Nie zmieniaj innych tabel `[mcp_servers.*]`. Jeśli tabela `lexscope` już istnieje, popraw ją zamiast dodawać drugą, bo TOML nie dopuszcza powtórzeń.

## Claude Desktop

| System | Plik |
|---|---|
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |
| Windows, wersja ze Sklepu Microsoft | `%LOCALAPPDATA%\Packages\Claude_pzs8sxrjxfjjc\LocalCache\Roaming\Claude\claude_desktop_config.json` |
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Linux | brak oficjalnej aplikacji; `mcp-config claude-desktop` wymaga `--write PLIK` |

Plik otworzysz też z aplikacji: Settings → Developer → Edit Config. `mcp-config claude-desktop` w Windows wybiera folder wersji ze Sklepu tylko wtedy, gdy zwykłego folderu `%APPDATA%\Claude` nie ma albo gdy właśnie tam jest plik konfiguracji. Zawsze porównaj ścieżkę z podglądu z tym, co otwiera Edit Config.

Wpis JSON (macOS):

```json
{
  "mcpServers": {
    "lexscope": {
      "command": "/path/to/lexscope/.venv/bin/python",
      "args": ["/path/to/lexscope/lexscope.py", "--release", "/path/to/lexscope/data/releases/pkg-…", "mcp"]
    }
  }
}
```

Windows. W JSON każdy ukośnik wsteczny piszesz podwójnie:

```json
{
  "mcpServers": {
    "lexscope": {
      "command": "C:\\lexscope\\.venv\\Scripts\\python.exe",
      "args": ["C:\\lexscope\\lexscope.py", "--release", "C:\\lexscope\\data\\releases\\pkg-…", "mcp"]
    }
  }
}
```

Ręcznie: jeśli plik ma już obiekt `"mcpServers"`, dodaj w nim tylko klucz `"lexscope"` (pamiętaj o przecinku po poprzednim serwerze). Nie wklejaj drugiego `"mcpServers"` i nie zastępuj całego pliku. Po zmianie zamknij Claude Desktop całkowicie (także z zasobnika lub paska menu) i uruchom ponownie. W Windows logi serwerów MCP są w `%APPDATA%\Claude\logs`.

## Antigravity

| Zakres | Plik |
|---|---|
| globalny, Linux i macOS | `~/.gemini/config/mcp_config.json` |
| globalny, Windows | `%USERPROFILE%\.gemini\config\mcp_config.json` |
| projekt | `.agents/mcp_config.json` w katalogu roboczym |

`mcp-config antigravity` zapisuje plik globalny. Pusty plik jest traktowany jak pusta konfiguracja. Wpis ma ten sam kształt `mcpServers` co w Claude Desktop, z tymi samymi zasadami dla Windows. Antigravity przyjmuje też w wpisie m.in. `disabled`, `enabledTools`, `disabledTools` i `timeoutSeconds`. LexScope ich nie ustawia, a `--write` zachowuje je w istniejącym wpisie.

Sprawdzenie: `agy mcp list` (CLI Antigravity) albo lista serwerów MCP w aplikacji, potem pytanie testowe w nowej rozmowie agenta. Jeśli Twoja wersja Antigravity pokazuje inny plik konfiguracji, wskaż go przez `--write PLIK`.

## Claude Code i inni klienci

Claude Code: `mcp-config claude` dopisuje wpis do `~/.claude.json` (zakres użytkownika). Inny klient stdio: `mcp-config generic --write PLIK` dla pliku w formacie `{"mcpServers": {…}}`, a w pozostałych przypadkach skopiuj `command` i `args` z podglądu do konfiguracji klienta.

## Gdy coś nie działa

| Objaw | Co zrobić |
|---|---|
| `--write` kończy się kodem 3, `unparsable` | plik nie jest czystym JSON lub TOML; popraw go albo dopisz wpis ręcznie według podglądu |
| `--check` zgłasza błąd | interpreter lub katalog wydania się zmienił; `uv sync --locked`, potem `mcp-config … --write` |
| klient nie widzi narzędzi | uruchom klienta ponownie; porównaj `config_path` z podglądu z plikiem, który klient faktycznie czyta |
| Windows: `UnicodeEncodeError` przy przekierowaniu wyniku CLI | ustaw `$env:PYTHONUTF8 = "1"` w PowerShell |
| chcesz cofnąć zapis | skopiuj `<plik>.lexscope-backup-…` z powrotem na miejsce pliku |

Lokalizacje plików klientów pochodzą z dokumentacji producentów (stan 17.12.2026). Klienci zmieniają je między wersjami. Rozstrzyga ścieżka, którą pokazuje sam klient.
