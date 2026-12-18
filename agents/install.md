# LexScope: instalacja przez agenta

Instrukcja dla asystenta AI z dostępem do terminala (Codex, Claude Code, Antigravity). Wersja 0.1.0-beta.1. Instrukcja dla człowieka: [INSTALL.md](../INSTALL.md).

<!-- project:install -->
**Repozytorium:** https://github.com/mateuszkardas/lexscope (LexScope, kod na MIT). Wydania danych i archiwa ZIP:
https://github.com/mateuszkardas/lexscope/releases. Klon Git: `git clone https://github.com/mateuszkardas/lexscope.git lexscope`.

Prompt do wklejenia w lokalnej sesji Codexa (albo innego asystenta z dostępem do terminala):

```text
Zainstaluj LexScope z https://github.com/mateuszkardas/lexscope według pliku agents/install.md z tego
repozytorium. Najpierw pokaż plan (pobrania, miejsce na dysku, zmiany w plikach) i poczekaj
na moją zgodę. Nie uruchamiaj skryptów z sieci przez potok do powłoki. Konfigurację MCP
najpierw pokaż, zapisz ją dopiero po mojej zgodzie i nie usuwaj innych serwerów. Na koniec
sprawdź instalację pytaniem „Co mówi art. 1 Konstytucji?”.
```
<!-- /project:install -->

## Zasady

- Potrzebna jest lokalna sesja z terminalem. Czat w przeglądarce nie uruchomi serwera MCP przez stdio. Powiedz to i zakończ.
- Przed pierwszą zmianą pokaż plan i poczekaj na zgodę (krok 0).
- Nie uruchamiaj skryptów z sieci przez potok (`curl … | sh`, `irm … | iex`). Bez sudo i administratora, wszystko w katalogu domowym.
- Polecenia LexScope uruchamiaj bez pytań: `--non-interactive` przy `setup`, `--json` tam, gdzie czytasz wynik. Stdout to wtedy jeden obiekt JSON, postęp idzie na stderr.
- Konfigurację klienta MCP zapisuj tylko po zgodzie użytkownika i tylko przez `mcp-config … --write` (scala, robi kopię, nie usuwa innych serwerów). Nie edytuj jej innymi narzędziami.
- Nie ustawiaj zmiennych `LEXSCOPE_*`. Nie pobieraj modelu ani orzeczeń bez wyraźnej prośby.

`P` to interpreter projektu: `.venv/bin/python` (Linux, macOS) albo `.venv\Scripts\python.exe` (Windows, PowerShell). W Windows przed poleceniami z `--json` ustaw `$env:PYTHONUTF8 = "1"`.

W PowerShell podstaw za `$P` wywołanie `& .\.venv\Scripts\python.exe`. Wielowierszowe polecenia z końcowym ukośnikiem odwrotnym połącz w jeden wiersz bez tych ukośników. Przed klonowaniem przejdź do katalogu domowego.

## 0. Rozpoznanie i plan

```sh
uname -sm; echo "$HOME"; df -h "$HOME"; command -v uv git python3; uv --version; python3 --version
```
```powershell
[System.Environment]::OSVersion; $HOME; Get-PSDrive ($HOME[0]); Get-Command uv,git,python,py -ErrorAction SilentlyContinue; uv --version
```

Pokaż użytkownikowi:

- Pobrania: uv (jeśli brak), Python zarządzany przez uv (ok. 100 MB, jeśli brak zgodnego ≥ 3.11), pakiety z PyPI (kilkadziesiąt MB), kod (Git lub ZIP), akty ok. 191 MB i znaleziska ok. 0,5 MB z GitHub Releases.
- Miejsce: ok. 1,6 GB danych po instalacji (indeks FTS5 budowany lokalnie, ok. 40 s), razem ok. 2 GB.
- Zmiany: katalog `~/lexscope` (Windows `$HOME\lexscope`) z danymi w `lexscope/data`; po zgodzie jeden wpis w konfiguracji klienta MCP.
- Koszt: bezpłatnie. Rozmowa i wyniki narzędzi trafiają do dostawcy modelu klienta AI.
- Wydanie beta jest podpisane kluczem testowym. Potrzebny będzie testowy klucz publiczny z opisu wydania na GitHub (krok 4).

## 1. uv i Python

Preferuj uv. Jeśli `uv --version` zawodzi: `winget install --id astral-sh.uv -e` (Windows), `brew install uv` (macOS), pakiet dystrybucji albo `pipx install uv` (Linux). Bez menedżera: archiwum i `.sha256` z https://github.com/astral-sh/uv/releases, sprawdź sumę, rozpakuj do katalogu użytkownika w PATH. uv pobierze Pythona sam.

Gdy uv nie da się zainstalować, a jest Python ≥ 3.11 z FTS5: `python3 -m venv .venv` i `.venv/bin/python -m pip install "mcp>=1.12,<2" "cryptography>=42"` (bez przypiętych wersji, wariant niesprawdzony). Powiedz o tym użytkownikowi.

## 2. Kod

Cel: `~/lexscope`. Jeśli katalog istnieje, zatrzymaj się i zapytaj.

- Git: polecenie `git clone` z ramki wyżej, potem `git -C ~/lexscope checkout v0.1.0-beta.1`.
- ZIP: z wydania `v0.1.0-beta.1` pobierz *Source code (zip)*, rozpakuj, zmień nazwę `lexscope-0.1.0-beta.1` na `lexscope` (PowerShell: `Expand-Archive`, `Rename-Item`).

## 3. Zależności i diagnostyka

```sh
cd ~/lexscope
uv sync --locked
$P lexscope.py doctor --json      # 0 ok; 3 = problems[] z hint
```

## 4. Dane

Za `KLUCZ` wstaw testowy klucz publiczny `18aa47981b268659e156d13a1e7d4d16eca80fa1e1527be69d696835a5732ce5` wyłącznie dla tej bety. Porównaj z opisem wydania na GitHubie. W razie rozbieżności zatrzymaj instalację. Ten sam kanał dystrybucji kodu i klucza nie zapewnia niezależnego potwierdzenia pochodzenia.

```sh
$P lexscope.py setup --dry-run --target data --profile basic --release-tag v0.1.0-beta.1 \
  --dev --dev-trust-key KLUCZ --non-interactive --json
```

Pokaż `plan.totals`, `plan.disk` i ostrzeżenia (`release_dev_signed` jest oczekiwane). Po zgodzie:

```sh
$P lexscope.py setup --target data --profile basic --release-tag v0.1.0-beta.1 \
  --release-download --dev --dev-trust-key KLUCZ --non-interactive --json
$P lexscope.py setup --verify --target data --json
```

Użytkownik ma już pliki wydania w katalogu? Zamiast `--release-tag … --release-download` podaj `--package-dir KATALOG --offline`. Kod 6 (przerwanie): powtórz to samo polecenie.

## 5. Sprawdzenie

```sh
$P lexscope.py find "art. 1 Konstytucji" --limit 1
$P lexscope.py unit DU/1974/141:art-52
```

Oczekiwane: `"mode": "address"`, `unit_id` `DU/1997/483:art-1`, tekst „Rzeczpospolita Polska jest dobrem wspólnym wszystkich obywateli.” i `url` `https://eli.gov.pl/eli/DU/1997/483/ogl`.

## 6. Klient MCP

Zapytaj, którego klienta używa użytkownik: `codex`, `claude-desktop`, `antigravity`, `claude` (Claude Code) albo `generic`.

```sh
$P lexscope.py mcp-config KLIENT --json            # podgląd: mcp.snippet, mcp.config_path, mcp.state
```

Pokaż `mcp.snippet` i `mcp.config_path`. Po zgodzie:

```sh
$P lexscope.py mcp-config KLIENT --write --check --json
```

Inny plik: `--write PLIK`. Claude Desktop na Linuksie nie ma domyślnego pliku. Kod 3 (`write.code` `unparsable` i inne): plik zostaje bez zmian. Pokaż wtedy wpis i poproś użytkownika o ręczne dopisanie ([clients.md](clients.md)). Potem użytkownik uruchamia klienta ponownie i zadaje pytanie testowe „Co mówi art. 1 Konstytucji?”.

## Kody zakończenia

| Kod | Znaczenie | Co zrobić |
|---:|---|---|
| 0 | ok | dalej |
| 1 | błąd (I/O, sieć, `--check`) | przeczytaj `error.message` lub `check.error` |
| 2 | błędna opcja, `error.parameter` | popraw opcję |
| 3 | zablokowane (środowisko, brak zgody na pobranie, brak wydania, odmowa zapisu konfiguracji) | pokaż `problems[]` lub `write.message`; nic nie zmieniono |
| 4 | częściowo (brak paczki, krok ręczny) | pokaż `plan.unavailable` i kroki `manual` |
| 5 | integralność (podpis, SHA-256, starsza paczka) | zatrzymaj się, zgłoś użytkownikowi |
| 6 | przerwano | powtórz to samo polecenie |
| 7 | anulowano w kreatorze | nic nie zmieniono |

Dalej: [usage.md](usage.md), [clients.md](clients.md), [update.md](update.md), [troubleshoot.md](troubleshoot.md).

## Opcje po udanej instalacji podstawowej

Tylko na osobną prośbę użytkownika:

- Qwen3 Embedding 0.6B lub 8B według [MODEL.md](../MODEL.md#qwen3-embedding). Zaproponuj najpierw indeks dla Konstytucji. Sprawdź wolne miejsce przed pobraniem modelu.
- JuDDGES według [JUDGMENTS.md](../JUDGMENTS.md). Najpierw uruchom wyłącznie `$P lexscope.py sync judgments --source juddges-pl-nsa --target data/juddges --download --dry-run --json`. Pokaż zakres, warunki, rozmiar i wymagania dysku. Poczekaj na wyraźną zgodę przed akceptacją warunków i pobraniem. Ten eksperymentalny importer obejmuje NSA i WSA. Nie dodawaj danych orzeczeń do Git.
