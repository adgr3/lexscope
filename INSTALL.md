# Instalacja LexScope 0.1.0-beta.1

LexScope to lokalna wyszukiwarka polskiego prawa: wiersz poleceń (CLI) i serwer MCP tylko do odczytu dla asystentów AI. Działa na CPU, bez kluczy API. Po instalacji wyszukiwanie działa offline.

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

Instrukcja dla agenta: [agents/install.md](agents/install.md). Klienci MCP: [agents/clients.md](agents/clients.md). Samouczek: [TUTORIAL.md](TUTORIAL.md).

## Zanim zaczniesz

| | |
|---|---|
| System | Linux (sprawdzony w becie). Windows 10/11 i macOS: polecenia opisane, testy w toku |
| Uprawnienia | zwykły użytkownik, bez administratora i sudo |
| Narzędzia | [uv](https://docs.astral.sh/uv/) (zalecane), opcjonalnie Git |
| Python | 3.11 lub nowszy (`requires-python` w pyproject.toml), z SQLite FTS5. uv pobierze go sam |
| Miejsce | ok. 2 GB na instalację podstawową (akty ok. 1,6 GB po instalacji) |
| Sieć | tylko do instalacji i aktualizacji; pobranie aktów ok. 191 MB, znalezisk ok. 0,5 MB |
| Koszt | bezpłatnie, bez kont i płatnych API |

Rozmiary opcjonalnych dodatków są w sekcji [Opcjonalne dodatki](#opcjonalne-dodatki).

**Co wychodzi z komputera.** LexScope nie wysyła zapytań i nie otwiera portu. Instalacja pobiera uv, Pythona, pakiety z PyPI, kod i paczki danych z GitHub. Asystent AI wysyła treść rozmowy i wyniki narzędzi (fragmenty przepisów, znaleziska) do swojego dostawcy modelu.

W poleceniach `P` oznacza interpreter projektu: `.venv/bin/python` na Linuksie i macOS, `.venv\Scripts\python.exe` w Windows. Wszystkie polecenia uruchamiasz w katalogu `lexscope`.

## 1. uv i Python

Sprawdź, co już masz:

```sh
uv --version
python3 --version        # Windows: py -3 --version albo python --version
```

Jeśli nie ma uv, zainstaluj go z menedżera pakietów: `winget install --id astral-sh.uv -e` (Windows), `brew install uv` (macOS), pakiet dystrybucji albo `pipx install uv` (Linux). Możesz też pobrać archiwum i plik `.sha256` ze [strony wydań uv](https://github.com/astral-sh/uv/releases), sprawdzić sumę i rozpakować. Nie uruchamiaj `curl … | sh` ani `irm … | iex`, bo to wykonuje skrypt z sieci bez sprawdzenia.

uv sam pobiera zgodnego Pythona, jeśli go brak. Bez uv (wariant niesprawdzony, wersje zależności nie są przypięte):

```sh
python3 -m venv .venv
.venv/bin/python -m pip install "mcp>=1.12,<2" "cryptography>=42"
```

## 2. Kod: Git albo ZIP

Git: wykonaj polecenie `git clone` z ramki na początku tego pliku, potem:

```sh
cd lexscope
git checkout v0.1.0-beta.1
```

ZIP: na stronie wydań wybierz `v0.1.0-beta.1` i pobierz **Source code (zip)**. Rozpakuj i zmień nazwę katalogu `lexscope-0.1.0-beta.1` na `lexscope`.

```powershell
# Windows PowerShell, w katalogu z pobranym plikiem
Expand-Archive lexscope-0.1.0-beta.1.zip -DestinationPath $HOME
Rename-Item $HOME\lexscope-0.1.0-beta.1 lexscope
cd $HOME\lexscope
```

Kod w ZIP nie ma własnego podpisu. Paczki danych są sprawdzane podpisem i sumami niezależnie od tego, skąd masz kod.

## 3. Zależności

```sh
uv sync --locked
$P lexscope.py doctor
```

`doctor` sprawdza system, Pythona, SQLite z FTS5, pakiety, uv, miejsce i zapis. Kod 0 oznacza, że można instalować. Kod 3 wypisuje problemy ze wskazówkami.

## 4. Dane

Dane trafiają do katalogu `data` w katalogu LexScope (`--target data`). Wtedy CLI i `mcp-config` znajdą wydanie bez dodatkowych opcji. Profil `basic` instaluje akty i znaleziska.

### Podpis wydania

Wydanie danych to manifest `lexscope-release.json`, podpis `lexscope-release.sig` i paczki. Instalator najpierw sprawdza podpis Ed25519 manifestu, potem SHA-256 każdej paczki i jej podpis, a dopiero potem aktywuje dane. Podmieniona lub uszkodzona paczka jest odrzucana (kod 5), poprzednie dane zostają.

Beta 0.1.0-beta.1 jest podpisana **kluczem testowym** (`signing: dev`). Instalator wypisze ostrzeżenie `release_dev_signed`. Dopóki właściciel nie opublikuje klucza produkcyjnego, instalacja wymaga `--dev --dev-trust-key KLUCZ`, gdzie `KLUCZ` to testowy klucz publiczny (64 znaki hex) z opisu wydania na GitHub. Bez niego wydanie zostanie odrzucone, bo kontrola nie jest osłabiana.

### Kreator (interaktywnie)

```sh
$P lexscope.py setup --release-tag v0.1.0-beta.1 --dev --dev-trust-key KLUCZ
```

Kreator pyta po polsku o katalog, profil, embeddingi, klienta MCP i tryb offline. Potem pokazuje plan z rozmiarami i licencjami oraz równoważne polecenie bez pytań. Pobiera paczki dopiero po odpowiedzi `t` na `Wykonać ten plan? [t/N]`.

### Bez pytań (agent, skrypt, brak terminala)

```sh
# plan: pobiera tylko manifest i podpis (kilka KB), niczego nie zapisuje
$P lexscope.py setup --dry-run --target data --profile basic --release-tag v0.1.0-beta.1 \
  --dev --dev-trust-key KLUCZ --non-interactive
# instalacja: --release-download to zgoda na pobranie paczek
$P lexscope.py setup --target data --profile basic --release-tag v0.1.0-beta.1 \
  --release-download --dev --dev-trust-key KLUCZ --non-interactive
```

Bez terminala (np. stdin z `/dev/null`) setup nigdy nie pyta. Brak wymaganej opcji kończy się kodem 2 z nazwą opcji. Z `--json` na stdout trafia jeden obiekt JSON, a postęp na stderr. Przerwanie (Ctrl+C, kod 6) wznawia to samo polecenie.

### Z lokalnego katalogu (bez sieci)

Pobierz z GitHub Releases wszystkie pliki wydania (manifest, podpis, paczki) do jednego katalogu, np. `~/Pobrane/lexscope-0.1.0-beta.1`:

```sh
$P lexscope.py setup --target data --profile basic --package-dir ~/Pobrane/lexscope-0.1.0-beta.1 \
  --offline --dev --dev-trust-key KLUCZ --non-interactive
```

Indeks wyszukiwania powstaje lokalnie. Trwa to ok. 40 s (zmierzone na szybkim dysku NVMe), dane zajmują ok. 1,6 GB.

## 5. Sprawdzenie i pierwsze pytanie

```sh
$P lexscope.py setup --verify --target data     # SHA-256 każdego pliku, kod 0 = ok
$P lexscope.py find "art. 1 Konstytucji"
$P lexscope.py find "art. 52 kp"
$P lexscope.py unit DU/1974/141:art-52
```

`find` rozpoznaje adres przepisu (`"mode": "address"`) i zwraca jednostkę z `unit_id`, podglądem tekstu i linkiem do eli.gov.pl. `unit` zwraca pełny tekst, plik źródłowy, stronę i flagi. Szukanie słowami: `find "rozwiązanie umowy bez wypowiedzenia"`. Akty historyczne: `find … --history`.

Pierwsze pytanie do asystenta po podłączeniu MCP: „Co mówi art. 1 Konstytucji?” albo „Pokaż art. 52 Kodeksu pracy”.

## 6. MCP w kliencie AI

```sh
$P lexscope.py mcp-config codex                 # podgląd, nic nie zapisuje
$P lexscope.py mcp-config codex --write --check # zapis obok innych serwerów, kopia, test
```

Zamiast `codex`: `claude-desktop`, `antigravity`, `claude` (Claude Code), `generic`. Lokalizacje plików, gotowe wpisy dla Windows i macOS oraz ręczne dopisywanie: [agents/clients.md](agents/clients.md). Po zapisie uruchom klienta ponownie. Ten sam wpis może dopisać setup: `--mcp codex --mcp-write`.

## Opcjonalne dodatki

| Dodatek | Jak | Pobranie | Na dysku |
|---|---|---:|---:|
| Historia: obwieszczenia o tekście jednolitym, odesłania między przepisami | `--profile extended` | w planie `--dry-run` | w planie |
| Model `sdadas/mmlw-e5-small`, wyszukiwanie semantyczne | niżej | ok. 488 MB | ok. 958 MB |
| JuDDGES `pl-nsa`, orzeczenia NSA (eksperymentalne) | niżej | ok. 31 GB | baza ok. 94 GB (szacunek, niezmierzony) |

**Model.** LexScope go nie rozpowszechnia. Instalator pobiera go z Hugging Face w przypiętej rewizji, sprawdza SHA-256 i lokalnie eksportuje do ONNX. Eksport wymaga osobnego interpretera z torch, transformers i onnx (`--model-python`, [MODEL.md](MODEL.md)). Wyszukiwanie semantyczne potrzebuje też paczki wektorów w wydaniu.

```sh
uv sync --locked --extra semantic
$P lexscope.py setup --dry-run --target data --profile extended --embeddings on --model-download \
  --release-tag v0.1.0-beta.1 --dev --dev-trust-key KLUCZ --non-interactive
```

Bez modelu wszystko działa tekstowo (FTS5). `setup` kończy się wtedy kodem 0 z ostrzeżeniem `model_not_installed`.

**JuDDGES.** Orzeczenia nie są częścią wydania i nigdy ich nie publikujemy. Moduł pobiera zbiór `JuDDGES/pl-nsa` bezpośrednio z Hugging Face na Twój komputer, w przypiętej rewizji, po jawnej zgodzie na warunki zbioru. Ścieżka jest eksperymentalna: sprawdzono ją tylko na danych syntetycznych. Setup nigdy jej nie uruchamia.

```sh
$P lexscope.py sync judgments --source juddges-pl-nsa --target ORZECZENIA --download --dry-run
```

Warunki, wznawianie i indeksowanie: [JUDGMENTS.md](JUDGMENTS.md).

## Aktualizacja, wycofanie, naprawa

```sh
git pull --ff-only && uv sync --locked                      # kod (Git)
$P lexscope.py setup --target data --profile basic --release-tag NOWY_TAG \
  --release-download --dev --dev-trust-key KLUCZ --non-interactive   # dane
$P lexscope.py mcp-config codex --write                     # wpis MCP wskazuje nowe wydanie
$P lexscope.py package rollback --target data               # powrót do poprzedniego wydania
$P lexscope.py setup --repair --target data --package-dir data/downloads/releases/TAG
```

Aktualizacja tworzy nowe wydanie obok poprzedniego i przełącza je atomowo. Paczka starsza niż aktywna jest odrzucana. `package rollback --to NAZWA` wraca do konkretnego wydania (nazwę podaje `execution.active_release_before` w raporcie setup). Pobrane pliki wydania zostają w `data/downloads/releases/<tag>/` i służą do naprawy bez sieci.

Kod z ZIP: rozpakuj nową wersję do nowego katalogu, przenieś do niego katalog `data`, wykonaj `uv sync --locked` i ponownie `mcp-config KLIENT --write`, bo zmieniły się ścieżki.

Usunięcie: usuń wpis `lexscope` z konfiguracji klienta MCP i katalog `lexscope` (razem z `data`).

## Windows

- Używaj PowerShell. Interpreter to `.venv\Scripts\python.exe`, np. `.venv\Scripts\python.exe lexscope.py doctor`.
- Ukośnik `\` na końcu wiersza z przykładów zastąp odwrotnym apostrofem `` ` `` albo pisz polecenie w jednym wierszu.
- Przed przekierowaniem wyniku do pliku lub potoku ustaw `$env:PYTHONUTF8 = "1"`, inaczej polskie znaki mogą dać `UnicodeEncodeError`.
- W plikach JSON (Claude Desktop, Antigravity) każdy `\` w ścieżce piszesz podwójnie: `C:\\lexscope\\.venv\\Scripts\\python.exe`. `mcp-config` robi to sam.
- Ścieżki z `~` zastąp `$HOME`, np. `--package-dir $HOME\Downloads\lexscope-0.1.0-beta.1`.
- Jeśli klient trzyma plik konfiguracji otwarty, zapis może się nie udać. Zamknij klienta i powtórz.

Kody zakończenia, JSON i szczegóły instalatora: [SETUP.md](SETUP.md). Format paczek i podpisów: [PACKAGES.md](PACKAGES.md).
