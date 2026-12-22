"""Project name, author and attribution address from one file (P05).

python -m tools.project show | check | sync

tools/project.json is the only place that holds the project name, the author and the
repository address used for attribution, together with the data licence (CC BY 4.0,
owner decision of 2026-12-16). Documents carry generated blocks

    <!-- project:BLOCK -->
    text rendered from tools/project.json
    <!-- /project:BLOCK -->

in the files listed in GENERATED. `sync` re-renders them, `check` reports stale, missing
or unknown blocks. tools/packages.py renders the same blocks into the LICENSES/ notices
and writes the attribution into every CC BY package manifest; `release export` runs
`check` on the exported tree and reports the author or the address anywhere outside a
generated block (tools/public_export.py). A rename is one edit of tools/project.json
followed by `sync`.
"""

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

from tools import version as ver

ROOT = Path(__file__).resolve().parent.parent
CONFIG = "tools/project.json"
SCHEMA = "lexscope-project-1"
BLOCK = re.compile(
    r"<!-- project:(?P<name>[a-z-]+) -->\n(?P<body>.*?)<!-- /project:(?P=name) -->",
    re.DOTALL,
)
# File (relative to the repository) -> blocks it must carry.
GENERATED = {
    "NOTICE": ("notice",),
    "README.md": ("attribution", "install"),
    "INSTALL.md": ("install",),
    "agents/install.md": ("install", "install-annex"),
    "SOURCES.md": ("attribution",),
    "licenses/acts.md": ("cc-by",),
    "licenses/history.md": ("cc-by",),
    "licenses/vectors.md": ("cc-by",),
    "licenses/findings.md": ("cc-by",),
    "licenses/lookup.md": ("cc-by",),
    "licenses/semantic.md": ("cc-by",),
}
# Never part of a configured value: they would turn the exemption into a hole.
FORBIDDEN_IN_VALUES = re.compile(r"@|/home/|/Users/|\\Users\\|[\r\n]")
DATA_KEYS = ("id", "status", "name", "name_en", "url", "deed_pl", "legalcode")
DATA_KEYS += ("scope", "scope_en", "decision")


class ProjectError(Exception):
    pass


def load(root=ROOT):
    path = Path(root) / CONFIG
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ProjectError(f"{CONFIG}: {e}") from e
    if cfg.get("schema") != SCHEMA:
        raise ProjectError(f"{CONFIG}: unknown schema")
    lic = cfg.get("data_licence") or {}
    need = {
        "name": cfg.get("name"),
        "author": cfg.get("author"),
        "repository_url": cfg.get("repository_url"),
        **{f"data_licence.{k}": lic.get(k) for k in DATA_KEYS},
    }
    for key, value in need.items():
        if not isinstance(value, str) or not value.strip():
            raise ProjectError(f"{CONFIG}: {key} missing")
    for key in ("name", "author", "repository_url"):
        if FORBIDDEN_IN_VALUES.search(cfg[key]):
            raise ProjectError(f"{CONFIG}: {key} holds a path, e-mail or line break")
    url = urlparse(cfg["repository_url"])
    if url.scheme != "https" or not url.netloc or len(url.path.strip("/")) < 3:
        raise ProjectError(f"{CONFIG}: repository_url must be an https:// address")
    return cfg


def attribution(cfg):
    """The attribution line users give when they share LexScope's elaborations."""
    return f"{cfg['name']}, {cfg['author']}, {cfg['repository_url']}, CC BY 4.0"


def data_licence(cfg):
    """Manifest fields of a CC BY 4.0 package (tools/packages.py)."""
    lic = cfg["data_licence"]
    return {
        "licence_id": lic["id"],
        "licence_url": lic["url"],
        "attribution": attribution(cfg),
        "licence_scope": lic["scope"],
    }


def _fields(cfg):
    lic = cfg["data_licence"]
    return {
        "name": cfg["name"],
        "author": cfg["author"],
        "url": cfg["repository_url"],
        "line": attribution(cfg),
        "lic_name": lic["name"],
        "lic_name_en": lic["name_en"],
        "lic_url": lic["url"],
        "deed_pl": lic["deed_pl"],
        "legalcode": lic["legalcode"],
        "scope": lic["scope"],
        "scope_en": lic["scope_en"],
        "decision": lic["decision"],
        # program version of this code (tools/version.py): install blocks name its tag
        "version": ver.VERSION,
        "tag": ver.TAG,
        "dev_key": ver.UPDATE_DEV_KEY,
    }


TEMPLATES = {
    "notice": """\
{name}'s own data elaborations (database structure, division into units, indexes,
relations, history, act embeddings/vectors) and {name}'s own findings write-ups are licensed
by {author} under the
  {lic_name_en}
  {lic_url} (deed in Polish: {deed_pl}),
{scope_en}. Owner decision of {decision}.
Opracowania danych i znaleziska {name}: {lic_name},
{scope}.

Attribution / oznaczenie: {line}
Point to the repository above and indicate whether you changed the material. Do not apply
additional terms or technical measures that restrict others under the licence.

Not covered by CC BY 4.0: the texts of normative acts and official documents (outside
copyright, see below), third-party material (model weights, Python dependencies, Lexifina's
material) and personal data. Publication of an individual finding also needs its editorial
and privacy approval (FINDINGS.md); the licence does not replace that review.
""",
    "attribution": """\
**Oznaczenie autorstwa opracowań na CC BY 4.0:** {line}
([{lic_name}]({deed_pl})). Wskaż ten adres i to, czy zmieniłeś materiał. Nazwa projektu,
autor i adres pochodzą z `tools/project.json`.
""",
    "install": """\
**Repozytorium:** {url} ({name}, kod na MIT). Wydanie testowe {version}:
{url}/releases/tag/{tag}.

Otwórz pusty folder na komputerze w ChatGPT Desktop (Codex), Claude Desktop (Code) lub Google Antigravity i wklej do rozmowy jedno zdanie. Nie musisz znać wersji, folderów ani poleceń.

**Instalacja:**

```text
Zainstaluj mi LexScope według https://mkardas.com/prawo.md i sprawdź, czy mogę pytać o przepisy.
```

**Nowa wersja programu** (przepisy i ustawienia zostają):

```text
Zaktualizuj mi LexScope według https://mkardas.com/prawo.md
```

**Co się zmieniło w prawie** (tylko sprawdzenie, baza bez zmian):

```text
Sprawdź, co się zmieniło w prawie od ostatniej synchronizacji.
```

**Nowe przepisy do lokalnej bazy** (po Twojej zgodzie, zwykle kilkadziesiąt MB z eli.gov.pl):

```text
Zsynchronizuj mi prawo. Pobierz najnowsze ustawy i rozporządzenia.
```

Dwa ostatnie zdania działają w aplikacji, do której dodano LexScope. Jeśli asystent nie wie, o co chodzi, dopisz „według https://mkardas.com/prawo.md”.

Pod tym adresem jest ta sama instrukcja co {url}/blob/{tag}/agents/install.md.
""",
    "install-annex": r"""## Aneks wykonawczy dla agenta

Wydanie: **LexScope {version}**, tag `{tag}`. Strona wydania: {url}/releases/tag/{tag}. Polecenia sprawdzono na Linuksie (ścieżki ze spacjami i polskimi literami). Wersje dla PowerShell 5.1 i 7 piszemy z myślą o Windows 10 i 11.

### A. Zasady wykonania

- Uruchamiaj polecenia sam. Każde polecenie LexScope z `--json` wypisuje na stdout jeden obiekt JSON. Na stderr trafiają krótkie etapy, pobrane MB i sygnał życia co 15 s. Czytaj stdout. Ze stderr przekazuj użytkownikowi tylko etapy. Nie wklejaj logów do rozmowy.
- Każdy blok poniżej zaczyna się od tych samych wierszy ze zmiennymi. Twoja powłoka może nie pamiętać stanu między poleceniami, więc wiersze ze zmiennymi wykonuj zawsze razem z poleceniem. Polecenia bloku wykonuj po kolei, chyba że opis kroku mówi inaczej. `L` to katalog LexScope użytkownika, `C` to kod tej wersji, `D` to dane (target instalacji), `P` to prywatny Python, `K` to testowy klucz publiczny.
- Jeśli piaskownica agenta (np. w Codexie) blokuje sieć albo zapis poza katalogiem roboczym, poproś o zgodę na uruchomienie tego jednego polecenia poza piaskownicą. Nie wyłączaj zabezpieczeń na stałe. Codex na Windows podaje w piaskownicy inny `%LOCALAPPDATA%` (podfolder `AC` aplikacji w `%LOCALAPPDATA%\Packages`), a sieć kończy się tam błędem `WinError 10013`. Rozpoznanie (krok C) i polecenia LexScope uruchamiaj więc od razu poza piaskownicą. Wynik „brak danych” albo „brak połączenia” z piaskownicy nie oznacza braku instalacji ani internetu.
- Bez administratora i sudo. Nie zmieniaj PATH, profili powłoki, ExecutionPolicy na stałe ani rejestru. Nie uruchamiaj skryptów z sieci przez potok.
- Kod 6 oznacza przerwanie. Powtórz wtedy to samo polecenie, bo praca wznawia się od miejsca przerwania. Kod 5 oznacza błąd integralności, np. SHA-256 albo podpis. Zatrzymaj się wtedy i opisz problem. Każdy błąd ma `error.hint` z następnym krokiem.
- Sieć: instalacja i aktualizacja programu łączą się z GitHub i z serwerami pakietów Pythona, synchronizacja prawa tylko z eli.gov.pl. Żadne polecenie nie wysyła pytań użytkownika.

Domyślne miejsce, zapisywalne bez administratora:

| System | `L` (katalog LexScope) |
|---|---|
| Windows | `%LOCALAPPDATA%\LexScope` |
| macOS | `~/Library/Application Support/LexScope` |
| Linux | `$XDG_DATA_HOME/lexscope`, domyślnie `~/.local/share/lexscope` |

Kod tej wersji trafia do `L/lexscope-{version}`, a dane do `L/data`. Każda wersja programu ma własny folder, dane są wspólne. Instalacja z beta.1 trzymała kod w `~/lexscope`, a dane w `~/lexscope/data`. Wiersze ze zmiennymi wykrywają ją i używają tych samych danych.

### B. Klucz testowy i granice zaufania

Wydanie podpisano **kluczem testowym**, a nie produkcyjnym. Jego publiczna część to `{dev_key}`, a key id to `bfca09b0f9c4200c`. Porównaj go z opisem wydania na stronie wydania. Jeśli się różni, zatrzymaj instalację. Klucz, kod i ta instrukcja pochodzą z tego samego kanału (GitHub i mkardas.com). Podpis chroni przed uszkodzeniem i podmianą pojedynczego pliku. Nie jest niezależnym potwierdzeniem pochodzenia. Powiedz użytkownikowi jednym zdaniem, że to beta z podpisem testowym. Ostrzeżenie `release_dev_signed` w wynikach jest oczekiwane. Program ma ten klucz wbudowany i sprawdza nim podpis każdej aktualizacji (krok N).

### C. Rozpoznanie bez zmian na dysku

PowerShell:

```powershell
$ProgressPreference = 'SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072; [Console]::OutputEncoding = [Text.Encoding]::UTF8; $env:PYTHONUTF8 = '1'
$L = Join-Path $env:LOCALAPPDATA 'LexScope'; $C = Join-Path $L 'lexscope-{version}'; $D = Join-Path $L 'data'; $P = Join-Path $C '.venv\Scripts\python.exe'; $K = '{dev_key}'
if (-not (Test-Path -LiteralPath (Join-Path $D 'releases\ACTIVE')) -and (Test-Path -LiteralPath (Join-Path $HOME 'lexscope\data\releases\ACTIVE'))) {{ $D = Join-Path $HOME 'lexscope\data' }}
$PSVersionTable.PSVersion.ToString(); [Environment]::OSVersion.VersionString; $env:PROCESSOR_ARCHITECTURE; [Math]::Round((Get-PSDrive -Name $env:LOCALAPPDATA.Substring(0,1)).Free / 1GB, 1)
"L=$L"; "D=$D"; "kod: $(Test-Path -LiteralPath $P)"; "dane: $(Test-Path -LiteralPath (Join-Path $D 'releases\ACTIVE'))"
"foldery programu: $((Get-ChildItem -LiteralPath $L -Directory -Filter 'lexscope-*' -ErrorAction SilentlyContinue).Name -join ', ')"
foreach ($x in @("$HOME\.codex", "$env:APPDATA\Claude", "$HOME\.gemini", "$HOME\.claude.json")) {{ "$x : $(Test-Path -LiteralPath $x)" }}
```

Linux i macOS:

```sh
case "$(uname -s)" in Darwin) L="$HOME/Library/Application Support/LexScope" ;; *) L="${{XDG_DATA_HOME:-$HOME/.local/share}}/lexscope" ;; esac
C="$L/lexscope-{version}"; D="$L/data"; P="$C/.venv/bin/python"; K={dev_key}
if [ ! -f "$D/releases/ACTIVE" ] && [ -f "$HOME/lexscope/data/releases/ACTIVE" ]; then D="$HOME/lexscope/data"; fi
uname -sm; df -h "$HOME" | tail -1; for x in curl wget unzip sha256sum shasum python3; do command -v "$x"; done
echo "L=$L"; echo "D=$D"; ls -d "$P" "$D/releases/ACTIVE" "$HOME/.codex" "$HOME/.config/Claude" "$HOME/Library/Application Support/Claude" "$HOME/.gemini" "$HOME/.claude.json" 2>&1
ls -d "$L"/lexscope-*/ 2>&1
```

`kod` to Python tej wersji (`P`), `dane` to `D/releases/ACTIVE`. Stan instalacji i dalsze kroki:

| Wynik | Stan | Dalej |
|---|---|---|
| brak danych | LexScope nie jest zainstalowany | zgoda na instalację, potem D, E, F, G, H |
| są dane i jest kod | jest program {version} albo nowszy; `update --check` poda, która wersja obsługuje dane | krok N; kroków D–F nie wykonuj |
| są dane, brak kodu, w folderach programu wersja nowsza niż {version} | instalacja nowsza niż ta strona | w wierszu ze zmiennymi wpisz w `C` nazwę tego folderu, potem krok N |
| są dane, brak kodu, jest folder `lexscope-0.1.0-beta.3` | wersja beta.3, ma polecenie `update` | w wierszu ze zmiennymi wpisz w `C` nazwę tego folderu, potem krok N |
| są dane, brak kodu, jest folder `lexscope-0.1.0-beta.2` albo `D` to `~/lexscope/data` (beta.1) | starsza wersja, bez polecenia `update` | zgoda na aktualizację, potem D, E, F, H, G |

Folder tej wersji bez `.venv` to przerwana instalacja albo aktualizacja. Traktuj go jak brak kodu: kroki D–F wznowią pracę. Kod w checkoucie Git aktualizuje się przez `git pull --ff-only` i bootstrap tego folderu, nie przez tę stronę. Klienta rozpoznaj po folderach konfiguracji: `.codex` oznacza Codexa, `Claude` oznacza Claude Desktop, `.gemini` oznacza Antigravity, a `.claude.json` oznacza Claude Code. Jeśli działasz w Codexie, klientem jest `codex`.

### D. Pobranie i sprawdzenie kodu (po zgodzie)

Zgodę zbierasz raz, przed tym krokiem. Nowa instalacja: pobranie około 250 MB (kod ok. 2 MB, uv, Python i pakiety około 60 MB, przepisy 189 MB), około 2 GB miejsca i kilka minut. Aktualizacja z beta.1, beta.2 albo beta.3: też około 250 MB, bo baza przepisów jest poprawiona. Z wyszukiwaniem po znaczeniu dodatkowo ok. 1,43 GB. Ustawienia zostają. Zmiany pobrane wcześniej z ELI program pomija do ponownej synchronizacji (ostrzeżenie `sync_overlay_outdated`), więc po teście zaproponuj ją od razu (krok O, około minuty). Ta zgoda obejmuje też ponowny zapis istniejącego wpisu LexScope w aplikacji (krok H). Kroki D, E i F wykonaj potem bez kolejnych pytań. Wyjątek: plan z kroku F wykaże brak miejsca (`plan.disk.verdict` inny niż `ok`) albo pobranie większe od zapowiedzianego o ponad 20%. Wtedy zatrzymaj się i zapytaj jeszcze raz.

Pobierz ZIP kodu wydania i jego sumę SHA-256. Porównaj sumę, zanim cokolwiek rozpakujesz. Adresy:

- {url}/releases/download/{tag}/lexscope-{version}-source.zip
- {url}/releases/download/{tag}/lexscope-{version}-source.zip.sha256
- podpisany manifest: {url}/releases/download/{tag}/lexscope-release.json i {url}/releases/download/{tag}/lexscope-release.sig (czyta je krok E)

PowerShell:

```powershell
$ProgressPreference = 'SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072; [Console]::OutputEncoding = [Text.Encoding]::UTF8; $env:PYTHONUTF8 = '1'
$L = Join-Path $env:LOCALAPPDATA 'LexScope'; $C = Join-Path $L 'lexscope-{version}'; $D = Join-Path $L 'data'; $P = Join-Path $C '.venv\Scripts\python.exe'; $K = '{dev_key}'
$U = '{url}/releases/download/{tag}'; $Z = Join-Path $L 'lexscope-{version}-source.zip'
New-Item -ItemType Directory -Force -Path $L | Out-Null
Invoke-WebRequest -UseBasicParsing -Uri "$U/lexscope-{version}-source.zip" -OutFile $Z
Invoke-WebRequest -UseBasicParsing -Uri "$U/lexscope-{version}-source.zip.sha256" -OutFile "$Z.sha256"
$want = ((Get-Content -LiteralPath "$Z.sha256" -Raw).Trim() -split '\s+')[0]; $got = (Get-FileHash -LiteralPath $Z -Algorithm SHA256).Hash.ToLower()
if ($got -ne $want) {{ Remove-Item -LiteralPath $Z; throw "SHA-256 ZIP-a nie zgadza sie: $got" }} else {{ "SHA-256 zgodne: $got" }}
Expand-Archive -LiteralPath $Z -DestinationPath $L -Force
```

Linux i macOS:

```sh
case "$(uname -s)" in Darwin) L="$HOME/Library/Application Support/LexScope" ;; *) L="${{XDG_DATA_HOME:-$HOME/.local/share}}/lexscope" ;; esac
C="$L/lexscope-{version}"; D="$L/data"; P="$C/.venv/bin/python"; K={dev_key}
U={url}/releases/download/{tag}; Z="$L/lexscope-{version}-source.zip"
mkdir -p "$L" && cd "$L" && curl -fL --retry 3 -o "$Z" "$U/lexscope-{version}-source.zip" && curl -fL --retry 3 -o "$Z.sha256" "$U/lexscope-{version}-source.zip.sha256"
cd "$L" && if command -v sha256sum >/dev/null; then sha256sum -c lexscope-{version}-source.zip.sha256; else shasum -a 256 -c lexscope-{version}-source.zip.sha256; fi
unzip -q -o "$Z" -d "$L" || python3 -m zipfile -e "$Z" "$L"
```

Jeśli nie ma `curl`, użyj `wget -O "$Z" "$U/lexscope-{version}-source.zip"` (i tak samo dla `.sha256`). Rozbieżna suma oznacza, że plik jest uszkodzony albo podmieniony. Usuń go, pobierz jeszcze raz, a przy drugiej rozbieżności przerwij. Plan awaryjny, gdy zasobu ZIP brakuje: ZIP tagu z GitHuba {url}/archive/refs/tags/{tag}.zip zapisany jako `L/lexscope-{version}-github.zip`. Ma ten sam folder główny `lexscope-{version}`. Nie ma pliku `.sha256`, więc sprawdza go dopiero krok E. Wynik `same_tree: true` przy `same_bytes: false` jest wtedy poprawny. Folder starszej wersji zostaje obok, bez zmian.

### E. Weryfikacja podpisu i środowisko Pythona

Najpierw sprawdź podpis i sumę, potem uruchamiaj bootstrap. `source-verify` potrzebuje tylko Pythona 3.11+ z pakietem `cryptography`, nie całego środowiska LexScope. Jeśli masz takiego Pythona (na Linuksie zwykle `python3`, na Windowsie `python` albo `py -3`, jeśli są zainstalowane), pierwszy wiersz bloku sprawdzi podpis manifestu wydania, sumę ZIP-a i rozpakowany kod. Bootstrap uruchom tylko wtedy, gdy tego Pythona nie ma albo brakuje `cryptography`: pobiera przypięte uv 0.13.7 (SHA-256 sprawdzane przed rozpakowaniem) i, jeśli trzeba, prywatnego Pythona 3.12, i tworzy `C/.venv`. Nie zmienia PATH ani systemu. Gdy instalacja w `D` używa wyszukiwania po znaczeniu, bootstrap sam dołącza numpy (`semantic_source` w wyniku). Najpierw `--check`/`-Check`, które nic nie zmienia. Sprawdź w wyniku `sizes` i `actions`, potem uruchom właściwy krok. Stdout to JSON `lexscope-bootstrap-1` z polami `status`, `exit_code` i `error.hint`. Po bootstrapie powtórz sprawdzenie podpisu Pythonem `$P` - ostatni wiersz bloku.

PowerShell:

```powershell
$ProgressPreference = 'SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072; [Console]::OutputEncoding = [Text.Encoding]::UTF8; $env:PYTHONUTF8 = '1'
$L = Join-Path $env:LOCALAPPDATA 'LexScope'; $C = Join-Path $L 'lexscope-{version}'; $D = Join-Path $L 'data'; $P = Join-Path $C '.venv\Scripts\python.exe'; $K = '{dev_key}'
if (-not (Test-Path -LiteralPath (Join-Path $D 'releases\ACTIVE')) -and (Test-Path -LiteralPath (Join-Path $HOME 'lexscope\data\releases\ACTIVE'))) {{ $D = Join-Path $HOME 'lexscope\data' }}
python "$C\lexscope.py" package source-verify --release-tag {tag} --zip "$L\lexscope-{version}-source.zip" --dev --dev-trust-key $K --json
powershell -NoProfile -ExecutionPolicy Bypass -File "$C\bootstrap\lexscope-bootstrap.ps1" -Check -Target $D
powershell -NoProfile -ExecutionPolicy Bypass -File "$C\bootstrap\lexscope-bootstrap.ps1" -Target $D -DevTrustKey $K
& $P "$C\lexscope.py" package source-verify --release-tag {tag} --zip "$L\lexscope-{version}-source.zip" --dev --dev-trust-key $K --json
```

Linux i macOS:

```sh
case "$(uname -s)" in Darwin) L="$HOME/Library/Application Support/LexScope" ;; *) L="${{XDG_DATA_HOME:-$HOME/.local/share}}/lexscope" ;; esac
C="$L/lexscope-{version}"; D="$L/data"; P="$C/.venv/bin/python"; K={dev_key}
if [ ! -f "$D/releases/ACTIVE" ] && [ -f "$HOME/lexscope/data/releases/ACTIVE" ]; then D="$HOME/lexscope/data"; fi
python3 "$C/lexscope.py" package source-verify --release-tag {tag} --zip "$L/lexscope-{version}-source.zip" --dev --dev-trust-key "$K" --json
sh "$C/bootstrap/lexscope-bootstrap.sh" --check --target "$D"
sh "$C/bootstrap/lexscope-bootstrap.sh" --target "$D" --dev-trust-key "$K"
"$P" "$C/lexscope.py" package source-verify --release-tag {tag} --zip "$L/lexscope-{version}-source.zip" --dev --dev-trust-key "$K" --json
```

`source-verify` sprawdza podpis manifestu wydania kluczem `K`. Potem porównuje ZIP i rozpakowany kod z wpisem `source` w manifeście. Oczekiwany wynik: `"ok": true`, `zip.same_bytes: true` (albo tylko `same_tree: true` przy ZIP-ie tagu) oraz `code.ok: true`. Inny wynik oznacza, że nie wolno instalować. Pierwsze uruchomienie przed bootstrapem może się nie udać wyłącznie dlatego, że nie ma Pythona albo pakietu `cryptography`; wtedy rozstrzyga powtórzone sprawdzenie po bootstrapie. Bootstrap z kodem 3 i `error.hint` oznacza brak miejsca, nieobsługiwaną platformę albo brak narzędzia. Przekaż użytkownikowi samą wskazówkę.

### F. Plan i instalacja przepisów

Najpierw plan (`--dry-run`, nic nie zmienia). Sprawdź w nim `plan.totals.transfer.bytes` (ok. 189 MB przy nowej instalacji) i `plan.disk` (ok. 1,14 GB po rozpakowaniu, 1,63 GB z indeksem tekstowym, `verdict: ok`). Gdy zgadza się z tym, na co użytkownik się zgodził, wykonaj instalację: to samo polecenie z `--release-download` zamiast `--dry-run`. Indeks tekstowy powstaje lokalnie w ok. 40 s. To jednorazowe przygotowanie spisu słów.

PowerShell:

```powershell
$ProgressPreference = 'SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072; [Console]::OutputEncoding = [Text.Encoding]::UTF8; $env:PYTHONUTF8 = '1'
$L = Join-Path $env:LOCALAPPDATA 'LexScope'; $C = Join-Path $L 'lexscope-{version}'; $D = Join-Path $L 'data'; $P = Join-Path $C '.venv\Scripts\python.exe'; $K = '{dev_key}'
if (-not (Test-Path -LiteralPath (Join-Path $D 'releases\ACTIVE')) -and (Test-Path -LiteralPath (Join-Path $HOME 'lexscope\data\releases\ACTIVE'))) {{ $D = Join-Path $HOME 'lexscope\data' }}
& $P "$C\lexscope.py" setup --dry-run --target $D --profile basic --release-tag {tag} --dev --dev-trust-key $K --non-interactive --json
& $P "$C\lexscope.py" setup --target $D --profile basic --release-tag {tag} --release-download --dev --dev-trust-key $K --non-interactive --json
```

Linux i macOS:

```sh
case "$(uname -s)" in Darwin) L="$HOME/Library/Application Support/LexScope" ;; *) L="${{XDG_DATA_HOME:-$HOME/.local/share}}/lexscope" ;; esac
C="$L/lexscope-{version}"; D="$L/data"; P="$C/.venv/bin/python"; K={dev_key}
if [ ! -f "$D/releases/ACTIVE" ] && [ -f "$HOME/lexscope/data/releases/ACTIVE" ]; then D="$HOME/lexscope/data"; fi
"$P" "$C/lexscope.py" setup --dry-run --target "$D" --profile basic --release-tag {tag} --dev --dev-trust-key "$K" --non-interactive --json
"$P" "$C/lexscope.py" setup --target "$D" --profile basic --release-tag {tag} --release-download --dev --dev-trust-key "$K" --non-interactive --json
```

Plan to pierwszy z dwóch wierszy z `setup`, instalacja to drugi. Przy aktualizacji ze starszej wersji plan pokaże `keep` dla przepisów i znalezisk, jeśli wydanie ich nie zmienia. Instalacja trwa wtedy ułamek sekundy. Wybór wyszukiwania po znaczeniu zostaje, a setup zapisuje w ustawieniach instalacji nową wersję programu. Przerwanie (kod 6) i błąd sieci: powtórz drugi wiersz. Ponowne uruchomienie po sukcesie niczego nie pobiera.

### G. Test pierwszego wyniku

```powershell
$ProgressPreference = 'SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072; [Console]::OutputEncoding = [Text.Encoding]::UTF8; $env:PYTHONUTF8 = '1'
$L = Join-Path $env:LOCALAPPDATA 'LexScope'; $C = Join-Path $L 'lexscope-{version}'; $D = Join-Path $L 'data'; $P = Join-Path $C '.venv\Scripts\python.exe'; $K = '{dev_key}'
if (-not (Test-Path -LiteralPath (Join-Path $D 'releases\ACTIVE')) -and (Test-Path -LiteralPath (Join-Path $HOME 'lexscope\data\releases\ACTIVE'))) {{ $D = Join-Path $HOME 'lexscope\data' }}
& $P "$C\lexscope.py" selftest --target $D --json
```

```sh
case "$(uname -s)" in Darwin) L="$HOME/Library/Application Support/LexScope" ;; *) L="${{XDG_DATA_HOME:-$HOME/.local/share}}/lexscope" ;; esac
C="$L/lexscope-{version}"; D="$L/data"; P="$C/.venv/bin/python"; K={dev_key}
if [ ! -f "$D/releases/ACTIVE" ] && [ -f "$HOME/lexscope/data/releases/ACTIVE" ]; then D="$HOME/lexscope/data"; fi
"$P" "$C/lexscope.py" selftest --target "$D" --json
```

`selftest` uruchamia w osobnych procesach te same polecenia, których użyje użytkownik. Sprawdza `find "art. 1 Konstytucji"`, odczyt `unit DU/1997/483:art-1` przez identyfikator, wyszukiwanie „czas pracy” i katalog znalezisk. Potem otwiera prawdziwą sesję MCP przez stdio i wywołuje `list_tools`, `find_units` („czas pracy”) oraz `get_unit` (art. 1 Konstytucji). Sukces wygląda tak: `status: ok`, `cli.ok: true`, `mcp_stdio.ok: true`, a w `answer` jest gotowe zdanie z cytatem i linkiem do ELI. Pokaż je użytkownikowi. `client.visible_verified: false` oznacza, że to był test z terminala, a nie z aplikacji. Ręcznie, np. dla pytań użytkownika: `"$P" "$C/lexscope.py" --target "$D" find "czas pracy" --limit 3` (PowerShell: `& $P "$C\lexscope.py" --target $D find "czas pracy" --limit 3`).

### H. Podłączenie do aplikacji (osobna zgoda)

`clients` pokazuje wykrytych klientów, ich pliki konfiguracji oraz istniejące wpisy LexScope z problemami, np. wpis z beta.1 przypięty do starego wydania (`fixed_release`). Najpierw podgląd bez zapisu. Pokaż `mcp.config_path` i zapytaj o zgodę. Dopiero po niej zapisz. `--write` scala wpis z istniejącą konfiguracją i robi kopię zapasową. Nie usuwa innych serwerów. Istniejący wpis LexScope zastępuje, nie dubluje go. Odmawia (kod 3, `name_taken`), jeśli nazwa `lexscope` należy do innego serwera. Za `codex` wstaw wykrytego klienta: `codex`, `claude-desktop`, `antigravity` albo `claude` (Claude Code).

```powershell
$ProgressPreference = 'SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072; [Console]::OutputEncoding = [Text.Encoding]::UTF8; $env:PYTHONUTF8 = '1'
$L = Join-Path $env:LOCALAPPDATA 'LexScope'; $C = Join-Path $L 'lexscope-{version}'; $D = Join-Path $L 'data'; $P = Join-Path $C '.venv\Scripts\python.exe'; $K = '{dev_key}'
if (-not (Test-Path -LiteralPath (Join-Path $D 'releases\ACTIVE')) -and (Test-Path -LiteralPath (Join-Path $HOME 'lexscope\data\releases\ACTIVE'))) {{ $D = Join-Path $HOME 'lexscope\data' }}
& $P "$C\lexscope.py" clients --target $D --json
& $P "$C\lexscope.py" mcp-config codex --target $D --json
& $P "$C\lexscope.py" mcp-config codex --target $D --write --check --json
```

```sh
case "$(uname -s)" in Darwin) L="$HOME/Library/Application Support/LexScope" ;; *) L="${{XDG_DATA_HOME:-$HOME/.local/share}}/lexscope" ;; esac
C="$L/lexscope-{version}"; D="$L/data"; P="$C/.venv/bin/python"; K={dev_key}
if [ ! -f "$D/releases/ACTIVE" ] && [ -f "$HOME/lexscope/data/releases/ACTIVE" ]; then D="$HOME/lexscope/data"; fi
"$P" "$C/lexscope.py" clients --target "$D" --json
"$P" "$C/lexscope.py" mcp-config codex --target "$D" --json
"$P" "$C/lexscope.py" mcp-config codex --target "$D" --write --check --json
```

Trzeci wiersz każdego bloku wykonaj dopiero po zgodzie. Przy aktualizacji ze starszej wersji wykonaj go dla każdego klienta, który według `clients` ma już wpis LexScope. Zgoda na aktualizację to obejmuje. Gdy żadna aplikacja nie ma wpisu, zapytaj o niego jak przy instalacji. Wpis uruchamia `P` z argumentami `C/lexscope.py --target D mcp`. Serwer czyta aktywne wydanie z `D/releases/ACTIVE` i aktywną synchronizację z `D/sync` przy każdym starcie. Po synchronizacji prawa i po aktualizacji samych danych wpis nie wymaga zmian. Po nowej wersji kodu zapisz go ponownie tym samym poleceniem (polecenie `update` robi to samo). `--check` uruchamia serwer z zapisanego wpisu i liczy jego narzędzia (`check.tools`). Pliki konfiguracji:

| Klient | Windows | macOS | Linux |
|---|---|---|---|
| Codex | `%USERPROFILE%\.codex\config.toml` | `~/.codex/config.toml` | `~/.codex/config.toml` |
| Claude Desktop | `%APPDATA%\Claude\claude_desktop_config.json` (wersja ze Sklepu Microsoft: `%LOCALAPPDATA%\Packages\Claude_<id>\LocalCache\Roaming\Claude`) | `~/Library/Application Support/Claude/claude_desktop_config.json` | brak oficjalnej aplikacji; użyj `--write PLIK` |
| Antigravity | `%USERPROFILE%\.gemini\config\mcp_config.json` | `~/.gemini/config/mcp_config.json` | `~/.gemini/config/mcp_config.json` |
| Claude Code | `%USERPROFILE%\.claude.json` | `~/.claude.json` | `~/.claude.json` |

Mów rozdzielnie, co sprawdzono. „Wyszukiwarka działa z terminala” znaczy, że selftest przeszedł. „Serwer odpowiada z zapisanego wpisu” znaczy, że przeszedł `--check`. „Narzędzie jest widoczne w aplikacji” potwierdza dopiero pytanie w nowej rozmowie po ponownym uruchomieniu aplikacji. Codex wczytuje serwery MCP przy starcie sesji, a Claude Desktop i Antigravity po ponownym uruchomieniu. Powiedz to wprost. Nie zamykaj aplikacji bez zgody. Kod 3 z `unparsable` oznacza, że plik konfiguracji ma błąd składni i został bez zmian. Pokaż wtedy `mcp.snippet` i miejsce do ręcznego wklejenia.

### I. Naprawa

```powershell
$ProgressPreference = 'SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072; [Console]::OutputEncoding = [Text.Encoding]::UTF8; $env:PYTHONUTF8 = '1'
$L = Join-Path $env:LOCALAPPDATA 'LexScope'; $C = Join-Path $L 'lexscope-{version}'; $D = Join-Path $L 'data'; $P = Join-Path $C '.venv\Scripts\python.exe'; $K = '{dev_key}'
if (-not (Test-Path -LiteralPath (Join-Path $D 'releases\ACTIVE')) -and (Test-Path -LiteralPath (Join-Path $HOME 'lexscope\data\releases\ACTIVE'))) {{ $D = Join-Path $HOME 'lexscope\data' }}
& $P "$C\lexscope.py" doctor --target $D --json
& $P "$C\lexscope.py" setup --verify --target $D --json
& $P "$C\lexscope.py" setup --repair --target $D --release-tag {tag} --release-download --dev --dev-trust-key $K --non-interactive --json
```

```sh
case "$(uname -s)" in Darwin) L="$HOME/Library/Application Support/LexScope" ;; *) L="${{XDG_DATA_HOME:-$HOME/.local/share}}/lexscope" ;; esac
C="$L/lexscope-{version}"; D="$L/data"; P="$C/.venv/bin/python"; K={dev_key}
if [ ! -f "$D/releases/ACTIVE" ] && [ -f "$HOME/lexscope/data/releases/ACTIVE" ]; then D="$HOME/lexscope/data"; fi
"$P" "$C/lexscope.py" doctor --target "$D" --json
"$P" "$C/lexscope.py" setup --verify --target "$D" --json
"$P" "$C/lexscope.py" setup --repair --target "$D" --release-tag {tag} --release-download --dev --dev-trust-key "$K" --non-interactive --json
```

`--verify` niczego nie zmienia. `--repair` pobiera tylko uszkodzone części i zachowuje stare do czasu udanej wymiany. Brak `.venv` albo błąd importu: uruchom ponownie bootstrap z kroku E. Brak `ACTIVE`: powtórz krok F. Uszkodzona synchronizacja nie dotyka wydania bazowego: `sync --rollback` (krok O) wraca do poprzedniej generacji.

### J. Odinstalowanie

Najpierw `--dry-run`: pokaż `plan.target.remove`, `plan.mcp_entries`, `plan.finish.paths` i `plan.bytes`. Po zgodzie `--yes`. Polecenie usuwa wyłącznie pliki LexScope: dane, wydania, pobrane paczki, indeks semantyczny, ustawienia instalacji oraz wpisy MCP wskazujące tę instalację (z kopią konfiguracji). Nieznanych plików i wpisów innych instalacji nie rusza. Kod, `.venv` i katalogi bootstrapu, także foldery starszych wersji programu, usuwa polecenie z `plan.finish` (`posix` albo `powershell`). Uruchom je jako osobne, ostatnie polecenie, bo Python z `.venv` nie może usunąć sam siebie. W Windows najpierw poproś o zamknięcie aplikacji AI, które używają LexScope, bo trzymają otwarty `python.exe` (kod `uninstall_locked`).

```powershell
$ProgressPreference = 'SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072; [Console]::OutputEncoding = [Text.Encoding]::UTF8; $env:PYTHONUTF8 = '1'
$L = Join-Path $env:LOCALAPPDATA 'LexScope'; $C = Join-Path $L 'lexscope-{version}'; $D = Join-Path $L 'data'; $P = Join-Path $C '.venv\Scripts\python.exe'; $K = '{dev_key}'
if (-not (Test-Path -LiteralPath (Join-Path $D 'releases\ACTIVE')) -and (Test-Path -LiteralPath (Join-Path $HOME 'lexscope\data\releases\ACTIVE'))) {{ $D = Join-Path $HOME 'lexscope\data' }}
& $P "$C\lexscope.py" uninstall --target $D --dry-run --json
$R = & $P "$C\lexscope.py" uninstall --target $D --yes --json | Out-String | ConvertFrom-Json; $R.status
if ($R.plan.finish) {{ Invoke-Expression $R.plan.finish.powershell }}
```

```sh
case "$(uname -s)" in Darwin) L="$HOME/Library/Application Support/LexScope" ;; *) L="${{XDG_DATA_HOME:-$HOME/.local/share}}/lexscope" ;; esac
C="$L/lexscope-{version}"; D="$L/data"; P="$C/.venv/bin/python"; K={dev_key}
if [ ! -f "$D/releases/ACTIVE" ] && [ -f "$HOME/lexscope/data/releases/ACTIVE" ]; then D="$HOME/lexscope/data"; fi
"$P" "$C/lexscope.py" uninstall --target "$D" --dry-run --json
"$P" "$C/lexscope.py" uninstall --target "$D" --yes --json > "${{TMPDIR:-/tmp}}/lexscope-uninstall.json"; cat "${{TMPDIR:-/tmp}}/lexscope-uninstall.json"
```

Na Linuksie i macOS wykonaj następnie dosłownie wartość `plan.finish.posix` z wyniku. Jest to jedno polecenie `rm -rf --` z pełnymi ścieżkami w cudzysłowach. Model Ollama zostaje, bo należy do Ollama. `left_alone` podaje polecenie, którym usuwa się go osobno. Przypomnij o ponownym uruchomieniu aplikacji klienta.

### K. Wariant opcjonalny: wyszukiwanie po znaczeniu (semantic small)

Tylko na wyraźną prośbę, po udanej instalacji podstawowej. Wektory korpusu są gotowe w wydaniu. Komputer użytkownika liczy tylko wektor pytania. Robi to lokalnie Ollama z modelem `qwen3-embedding:0.6b`, który musi mieć dokładny digest `ac6da0dfba84`. Rozmiary: indeks ok. 1,43 GB pobrania w czterech podpisanych częściach, szczyt ok. 2,5 GB miejsca w trakcie, ok. 1,4 GB po instalacji. Model w Ollama ma ok. 640 MB. Python dostaje dodatkowo numpy (ok. 60 MB). Potrzebne są trzy osobne zgody:

1. **Instalacja Ollama** z oficjalnego instalatora ollama.com, jeśli `http://127.0.0.1:11434/api/version` nie odpowiada. Windows: pobierz https://ollama.com/download/OllamaSetup.exe do `$env:TEMP` i uruchom (`Start-Process -FilePath "$env:TEMP\OllamaSetup.exe" -Wait`). Instalator przeprowadzi użytkownika przez kolejne kroki. macOS: pobierz https://ollama.com/download/Ollama.dmg, otwórz go i poproś użytkownika o przeciągnięcie aplikacji do folderu Programy. Linux: pobierz https://ollama.com/install.sh do pliku `${{TMPDIR:-/tmp}}/ollama-install.sh` i pokaż go. Wymaga sudo, więc poproś użytkownika, żeby uruchomił `sh` z tym plikiem sam w terminalu. Nie uruchamiaj go przez potok.
2. **Pobranie modelu** do Ollama: flaga `--ollama-pull`. LexScope pobiera tylko model o zgodnym digeście i odrzuca inny.
3. **Pobranie indeksu**: `--semantic small` razem z `--release-download`.

```powershell
$ProgressPreference = 'SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072; [Console]::OutputEncoding = [Text.Encoding]::UTF8; $env:PYTHONUTF8 = '1'
$L = Join-Path $env:LOCALAPPDATA 'LexScope'; $C = Join-Path $L 'lexscope-{version}'; $D = Join-Path $L 'data'; $P = Join-Path $C '.venv\Scripts\python.exe'; $K = '{dev_key}'
if (-not (Test-Path -LiteralPath (Join-Path $D 'releases\ACTIVE')) -and (Test-Path -LiteralPath (Join-Path $HOME 'lexscope\data\releases\ACTIVE'))) {{ $D = Join-Path $HOME 'lexscope\data' }}
powershell -NoProfile -ExecutionPolicy Bypass -File "$C\bootstrap\lexscope-bootstrap.ps1" -Target $D -DevTrustKey $K -Semantic
& $P "$C\lexscope.py" setup --dry-run --target $D --semantic small --release-tag {tag} --dev --dev-trust-key $K --non-interactive --json
& $P "$C\lexscope.py" setup --target $D --semantic small --release-tag {tag} --release-download --ollama-pull --dev --dev-trust-key $K --non-interactive --json
& $P "$C\lexscope.py" --target $D find "ochrona życia prywatnego" --mode semantic --limit 3
```

```sh
case "$(uname -s)" in Darwin) L="$HOME/Library/Application Support/LexScope" ;; *) L="${{XDG_DATA_HOME:-$HOME/.local/share}}/lexscope" ;; esac
C="$L/lexscope-{version}"; D="$L/data"; P="$C/.venv/bin/python"; K={dev_key}
if [ ! -f "$D/releases/ACTIVE" ] && [ -f "$HOME/lexscope/data/releases/ACTIVE" ]; then D="$HOME/lexscope/data"; fi
sh "$C/bootstrap/lexscope-bootstrap.sh" --target "$D" --dev-trust-key "$K" --semantic
"$P" "$C/lexscope.py" setup --dry-run --target "$D" --semantic small --release-tag {tag} --dev --dev-trust-key "$K" --non-interactive --json
"$P" "$C/lexscope.py" setup --target "$D" --semantic small --release-tag {tag} --release-download --ollama-pull --dev --dev-trust-key "$K" --non-interactive --json
"$P" "$C/lexscope.py" --target "$D" find "ochrona życia prywatnego" --mode semantic --limit 3
```

Bez zgody na pobranie modelu pomiń `--ollama-pull`. Plan pokaże wtedy brakujący model jako krok do wykonania. Pobieranie indeksu wznawia się po przerwaniu. Wybór zapisuje się w instalacji i działa w `find`, w MCP i w przeglądarce. Aktualizacja programu go zachowuje. Wyłączenie: to samo polecenie `setup` z `--semantic none` zamiast `--semantic small`, bez `--release-download`. Ostrzeżenie `semantic_unavailable` oznacza brak numpy w środowisku. Pomaga wtedy pierwszy wiersz z bootstrapem (`--semantic`/`-Semantic`). Ostrzeżenie `optional_qwen-small_skipped` w `execution.warnings` oznacza, że indeks nie został zainstalowany (np. brak części albo błąd sumy). Wyszukiwanie tekstowe działa dalej. Powiedz to użytkownikowi i powtórz to samo polecenie. Sukces potwierdza dopiero wynik `find --mode semantic`. Orzeczenia są osobną opcją, wyłącznie na wyraźną prośbę.

### L. Kody zakończenia

| Kod | Znaczenie | Co zrobić |
|---:|---|---|
| 0 | ok (ostrzeżenia w `warnings`) | dalej |
| 1 | błąd: I/O, sieć, `--check` | przeczytaj `error.message` i `error.hint` |
| 2 | błędna opcja (`error.parameter`) | popraw polecenie |
| 3 | zablokowane: środowisko, brak zgody, brak wydania, odmowa zapisu konfiguracji, trwa inna synchronizacja | pokaż `error.hint`; nic nie zmieniono |
| 4 | częściowo: brak paczki, krok ręczny; w `sync` część dokumentów czeka na ponowienie | pokaż `plan.unavailable` albo `retry`; `sync` powtórz później |
| 5 | integralność: podpis, SHA-256, starsza paczka, nowa generacja synchronizacji nie przeszła kontroli | zatrzymaj się i zgłoś; poprzedni stan działa |
| 6 | przerwano | powtórz to samo polecenie |
| 7 | anulowano w kreatorze | nic nie zmieniono |
| 8 | `sync`: brak połączenia z eli.gov.pl albo odmowa serwera | nic nie zmieniono, wyszukiwanie offline działa; spróbuj później |

### M. Czat bez dostępu do komputera

Instalacji, aktualizacji programu ani synchronizacji nie da się wykonać bez terminala na komputerze użytkownika. Zastosuj wtedy krótką odpowiedź z sekcji „Najpierw sprawdź, gdzie działa asystent” na początku instrukcji i wstaw zdanie, o które prosił użytkownik. Nie instaluj niczego w chmurze.

Jeśli w rozmowie masz narzędzia LexScope (aplikacja z dodanym serwerem MCP), możesz tylko sprawdzać: `get_sync_status` podaje daty z lokalnej bazy, `check_law_changes` pyta eli.gov.pl o zmiany od ostatniej synchronizacji (`act` zawęża do jednego aktu, np. Kodeksu pracy) i niczego nie zapisuje, `get_update_info` podaje wersję programu i polecenia dla tej instalacji. Powiedz wprost, że pobranie zmian do bazy albo nowej wersji programu wymaga asystenta z terminalem, np.:

> Według ELI od 16 grudnia pojawiło się 46 nowych aktów. Z tej rozmowy nie mogę ich pobrać do Twojej bazy. Otwórz Codex w ChatGPT Desktop (albo zakładkę Code w Claude Desktop) i napisz: „Zsynchronizuj mi prawo. Pobierz najnowsze ustawy i rozporządzenia.”

### N. Aktualizacja programu (beta.3 i nowsze)

Dla instalacji od beta.3 (krok C). Jeśli jest w niej beta.3, wpisz w `C` folder `lexscope-0.1.0-beta.3`. Starsze wersje nie mają polecenia `update`: aktualizuj je krokami D, E, F, H, G.

```powershell
$ProgressPreference = 'SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072; [Console]::OutputEncoding = [Text.Encoding]::UTF8; $env:PYTHONUTF8 = '1'
$L = Join-Path $env:LOCALAPPDATA 'LexScope'; $C = Join-Path $L 'lexscope-{version}'; $D = Join-Path $L 'data'; $P = Join-Path $C '.venv\Scripts\python.exe'; $K = '{dev_key}'
if (-not (Test-Path -LiteralPath (Join-Path $D 'releases\ACTIVE')) -and (Test-Path -LiteralPath (Join-Path $HOME 'lexscope\data\releases\ACTIVE'))) {{ $D = Join-Path $HOME 'lexscope\data' }}
& $P "$C\lexscope.py" update --check --target $D --json
& $P "$C\lexscope.py" update --target $D --json
& $P "$C\lexscope.py" update --target $D --yes --json
```

```sh
case "$(uname -s)" in Darwin) L="$HOME/Library/Application Support/LexScope" ;; *) L="${{XDG_DATA_HOME:-$HOME/.local/share}}/lexscope" ;; esac
C="$L/lexscope-{version}"; D="$L/data"; P="$C/.venv/bin/python"; K={dev_key}
if [ ! -f "$D/releases/ACTIVE" ] && [ -f "$HOME/lexscope/data/releases/ACTIVE" ]; then D="$HOME/lexscope/data"; fi
"$P" "$C/lexscope.py" update --check --target "$D" --json
"$P" "$C/lexscope.py" update --target "$D" --json
"$P" "$C/lexscope.py" update --target "$D" --yes --json
```

Pierwszy wiersz pyta GitHub o najnowsze wydanie, także testowe (prerelease), i niczego nie zmienia. Pola: `status` (`up_to_date`, `update_available`, `update_incomplete`, `newer_installed`, `no_release`), `installed.version`, `latest.version`, `latest.prerelease`, `summary`, `ask_user` i `download_estimate.total_bytes`. Przy `up_to_date` niczego nie pobieraj. Uruchom wtedy drugi wiersz (plan, bez zmian): jego `warnings` i `mcp_fix` pokazują wpis w aplikacji, który wskazuje inny folder programu. Takie polecenie naprawy wykonaj po zgodzie. Potem test z kroku G.

Przy `update_available` albo `update_incomplete` zapytaj o zgodę słowami z `ask_user`. Przy przejściu z beta.3 podaj jednak ok. 250 MB (ta wersja ma poprawioną bazę przepisów), a z wyszukiwaniem po znaczeniu dodatkowo ok. 1,43 GB. Dodaj, którą aplikację trzeba będzie uruchomić ponownie. Po zgodzie trzeci wiersz robi wszystko sam: pobiera ZIP do `L`, porównuje SHA-256 z podpisanym manifestem (klucz wbudowany w program) przed rozpakowaniem, tworzy obok folder `L/lexscope-WERSJA`, uruchamia jego bootstrap (z numpy, jeśli instalacja używa wyszukiwania po znaczeniu), `source-verify`, `setup` z nowym tagiem (dane bez zmian zostają, zmienione pobiera), zapisuje ponownie każdy wpis LexScope w aplikacjach (z kopią, bez duplikatów) i uruchamia `selftest`.

Wynik: `status: updated`, `old_version`, `new_version`, `steps.selftest.ok`, `steps.mcp` (aplikacje i pliki), `kept` (dane, ustawienia, wybór semantyczny, stary folder), `restart` i `cleanup`. Przekaż `restart` użytkownikowi. Dalsze polecenia wykonuj nowym Pythonem z `program.python` i kodem z `program.code`. Stary folder zostaje. Jego usunięcie (`cleanup`) zaproponuj dopiero, gdy nowa wersja działa w aplikacji. Nie używaj do tego `uninstall`. Kod 6 albo przerwanie: powtórz trzeci wiersz, aktualizacja wznowi się (`update_incomplete`). Kod 5: zatrzymaj się. `rate_limited`: GitHub przyjmuje 60 zapytań na godzinę bez logowania, spróbuj później. `git_checkout`: kod z Gita aktualizuje się przez `git pull --ff-only`.

### O. Zmiany w prawie i synchronizacja z ELI

Lokalna baza to wydanie z określonego dnia. `sync` dokłada do niej zmiany opublikowane potem w ELI (nowe akty, nowe teksty jednolite, zmiany statusu) jako osobną warstwę w `D/sync`. Pliki wydania bazowego zostają bez zmian. Nie ma procesów w tle: wszystko dzieje się na prośbę użytkownika.

```powershell
$ProgressPreference = 'SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072; [Console]::OutputEncoding = [Text.Encoding]::UTF8; $env:PYTHONUTF8 = '1'
$L = Join-Path $env:LOCALAPPDATA 'LexScope'; $C = Join-Path $L 'lexscope-{version}'; $D = Join-Path $L 'data'; $P = Join-Path $C '.venv\Scripts\python.exe'; $K = '{dev_key}'
if (-not (Test-Path -LiteralPath (Join-Path $D 'releases\ACTIVE')) -and (Test-Path -LiteralPath (Join-Path $HOME 'lexscope\data\releases\ACTIVE'))) {{ $D = Join-Path $HOME 'lexscope\data' }}
& $P "$C\lexscope.py" sync --status --target $D --json
& $P "$C\lexscope.py" sync --check --target $D --json
& $P "$C\lexscope.py" sync --dry-run --target $D --json
& $P "$C\lexscope.py" sync --target $D --yes --json
```

```sh
case "$(uname -s)" in Darwin) L="$HOME/Library/Application Support/LexScope" ;; *) L="${{XDG_DATA_HOME:-$HOME/.local/share}}/lexscope" ;; esac
C="$L/lexscope-{version}"; D="$L/data"; P="$C/.venv/bin/python"; K={dev_key}
if [ ! -f "$D/releases/ACTIVE" ] && [ -f "$HOME/lexscope/data/releases/ACTIVE" ]; then D="$HOME/lexscope/data"; fi
"$P" "$C/lexscope.py" sync --status --target "$D" --json
"$P" "$C/lexscope.py" sync --check --target "$D" --json
"$P" "$C/lexscope.py" sync --dry-run --target "$D" --json
"$P" "$C/lexscope.py" sync --target "$D" --yes --json
```

- **Wiersz 1, stan** (bez sieci): `base.as_of` to data wydania bazowego, `last_success` to ostatnia synchronizacja (`null`: jeszcze nie było), `last_check` to ostatnie sprawdzenie, `retry` to dokumenty czekające na ponowienie.
- **Wiersz 2, sprawdzenie** (zwykle jedno zapytanie do ELI, 1–2 MB, bez zgody, baza bez zmian): `message`, `counts` (`new_act`, `new_amending_act`, `new_regulation`, `repealed`, `status_changed`, `new_unified_text`, `metadata_only`), listy `new_acts`, `status_changes`, `unified_texts`, `amended_local_acts`, `awaiting_text` i `changes`. Pytanie o jeden akt, np. Kodeks pracy: ustal jego ELI (`acts "kodeks pracy"` albo MCP `find_acts`) i szukaj go w tych listach.
- **Wiersz 3, plan** (bez zmian w bazie): `plan.documents_to_fetch`, `plan.estimated_bytes`, `plan.estimated_seconds`. To szacunek, bo ELI nie podaje rozmiarów plików. Na tej podstawie zapytaj o zgodę.
- **Wiersz 4, synchronizacja** (tylko po zgodzie): pobiera teksty z eli.gov.pl, buduje nową warstwę i włącza ją dopiero po sprawdzeniu. Pierwsza synchronizacja po instalacji pobrała w teście ok. 100 MB w ok. minutę. Kolejne zwykle kilka do kilkudziesięciu MB. Wynik: `message`, `texts.new_or_replaced`, `texts.replaced_base_texts`, `amended_local_acts`, `awaiting_text`, `retry`, `documents.bytes_downloaded`, `duration_seconds`. Ponowne uruchomienie bez nowych zmian w ELI nic nie pobiera i nie tworzy nowej warstwy.

Jak czytać wynik:

- **Nowela nie zmienia tekstu aktu zmienianego.** `amended_local_acts` wymienia akty z bazy, które zmieniono nowym aktem. Ich tekst w bazie jest sprzed zmiany, dopóki ELI nie opublikuje tekstu ujednoliconego. Nowela sama jest w bazie i można ją cytować.
- `awaiting_text`: nowe akty bez pliku w ELI. Są ich tytuły, tekst pobierze kolejna synchronizacja.
- `retry` z `reason: needs_ocr`: dokument bez warstwy tekstowej (skan). Metadane są, tekstu nie ma w wyszukiwaniu. Inne powody to błędy pobrania (kod 4): powtórz później to samo polecenie.
- `metadata_only`: zmiana samych metadanych w ELI, bez zmiany tekstu.
- `vectors`: przy włączonym wyszukiwaniu semantycznym (krok K) i działającej lokalnej Ollamie z tym samym modelem `sync` liczy wektory tylko dla nowych tekstów, najwyżej ok. 4 minuty w jednym przebiegu (`state: partial`: resztę dokończy kolejna synchronizacja z nowymi zmianami albo `sync --yes --vectors-minutes 60`; przebieg bez zmian w ELI nie liczy wektorów i kończy się w kilka sekund). Bez Ollamy `state: skipped` z powodem w `message`: synchronizacja jest udana, a nowe teksty są znajdowane wyszukiwaniem tekstowym.

Kody `sync`: 0 ok, 3 brak instalacji albo trwa inna synchronizacja, 4 częściowo, 5 nowa warstwa nie przeszła kontroli (poprzednia działa), 6 przerwano (powtórz to samo polecenie, pobrane pliki zostają), 8 brak połączenia z eli.gov.pl (nic nie zmieniono, wyszukiwanie offline działa). Powrót do poprzedniej warstwy: to samo polecenie z `--rollback` zamiast `--yes`. Wyszukiwanie z terminala widzi zmiany od razu. Aplikacja AI może potrzebować nowej rozmowy albo ponownego uruchomienia.
""",
    "cc-by": """\
**Licencja opracowania: CC BY 4.0.** {author} udostępnia opracowanie {name} zawarte w tej
paczce na licencji {lic_name}:
{lic_url} (opis po polsku: {deed_pl},
tekst prawny: {legalcode}).
Licencji udzielono {scope}
(art. 4 ustawy z dnia 4 lutego 1994 r. o prawie autorskim i prawach pokrewnych). Decyzja
właściciela z {decision} (SOURCES.md).

- **Oznaczenie** (sekcja 3(a)(1)): „{line}”. Adres materiału: {url}.
- **Zmiany:** wskaż, czy i jak zmieniłeś materiał. Zmiany wprowadzone przez {name} względem
  źródeł opisuje sekcja „Zmiany” tego pliku.
- **Bez dodatkowych ograniczeń** (sekcja 2(a)(5)(B)): nie nakładaj warunków prawnych ani
  środków technicznych, które ograniczają innym korzystanie z materiału na warunkach licencji.
- Licencja nie obejmuje tekstów aktów ani materiałów osób trzecich (model, zależności,
  materiał Lexifiny) i nie rozstrzyga kwestii danych osobowych. Brak gwarancji: sekcja 5.
""",
}


def block_text(name, cfg):
    if name not in TEMPLATES:
        raise ProjectError(f"unknown generated block {name!r}")
    return TEMPLATES[name].format(**_fields(cfg))


def render(text, cfg):
    """text with every generated block re-rendered from cfg."""
    return BLOCK.sub(
        lambda m: (
            f"<!-- project:{m['name']} -->\n{block_text(m['name'], cfg)}"
            f"<!-- /project:{m['name']} -->"
        ),
        text,
    )


def valid_blocks(text, cfg):
    """(start, end) of the blocks whose text equals the rendering from cfg."""
    out = []
    for m in BLOCK.finditer(text):
        if m["name"] in TEMPLATES and m["body"] == block_text(m["name"], cfg):
            out.append(m.span())
    return out


def check(root=ROOT, cfg=None):
    """Problems of the generated blocks under root: [{path, block, problem}]."""
    root = Path(root)
    cfg = cfg or load(root)
    problems = []
    for rel, blocks in GENERATED.items():
        p = root / rel
        if not p.is_file():
            problems.append({"path": rel, "block": None, "problem": "missing file"})
            continue
        text = p.read_text(encoding="utf-8")
        found = {}
        for m in BLOCK.finditer(text):
            found.setdefault(m["name"], []).append(m["body"])
        for name in blocks:
            if name not in found:
                problems.append({"path": rel, "block": name, "problem": "missing"})
        for name, bodies in found.items():
            if name not in blocks:
                problems.append({"path": rel, "block": name, "problem": "unexpected"})
                continue
            if any(b != block_text(name, cfg) for b in bodies):
                problems.append({"path": rel, "block": name, "problem": "stale"})
    return problems


def sync(root=ROOT):
    root = Path(root)
    cfg = load(root)
    changed = []
    for rel in GENERATED:
        p = root / rel
        text = p.read_text(encoding="utf-8")
        new = render(text, cfg)
        if new != text:
            p.write_text(new, encoding="utf-8")
            changed.append(rel)
    return {"changed": changed, "problems": check(root, cfg)}


def scanner_rules(cfg):
    """Strings release export masks inside generated blocks and reports elsewhere."""
    account = urlparse(cfg["repository_url"]).path.strip("/").split("/")[0]
    markers = [cfg["author"], cfg["repository_url"].split("://", 1)[1]]
    if len(account) >= 3:
        markers.append(account)
    return {
        "mask": sorted({cfg["author"], cfg["repository_url"]}, key=len, reverse=True),
        "markers": markers,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m tools.project", description=__doc__)
    ap.add_argument("command", choices=("show", "check", "sync"))
    ap.add_argument("--root", type=Path, default=ROOT)
    a = ap.parse_args(argv)
    try:
        if a.command == "show":
            cfg = load(a.root)
            out = {"config": cfg, "attribution": attribution(cfg)}
        elif a.command == "check":
            out = {"problems": check(a.root)}
        else:
            out = sync(a.root)
    except ProjectError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 1 if out.get("problems") else 0


if __name__ == "__main__":
    sys.exit(main())
