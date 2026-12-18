# Diagnostyka, plan i instalator (N04, N05)

`doctor`, `status` i `setup --dry-run` tylko czytają. Nie tworzą katalogów, nie zmieniają
konfiguracji, nie pobierają danych ani modeli, nie łączą się z siecią i nie otwierają baz
orzeczeń. Wyjątek: `setup --dry-run --release-tag TAG` pobiera do pamięci manifest wydania
i jego podpis (kilka KB, S10), bez paczek i bez zapisu. SQLite otwierają w trybie `mode=ro`, i to dopiero po sprawdzeniu nagłówka pliku,
dziennika `-journal` i plików tymczasowych. `setup` bez `--dry-run` wykonuje ten sam plan
z lokalnych paczek (sekcja [Instalator](#instalator-n05)). Kod:
[tools/setup_plan.py](tools/setup_plan.py), [tools/installer.py](tools/installer.py), metadane
komponentów: [tools/setup_catalogue.json](tools/setup_catalogue.json), testy:
test_setup_plan.py, test_installer.py.

```sh
P=.venv/bin/python
$P lexscope.py doctor [--target KATALOG] [--json]
$P lexscope.py status [--target KATALOG] [--json]
$P lexscope.py setup --dry-run [--target KATALOG] [--profile basic|extended|research|manual] \
   [--component ID ...] [--embeddings off|auto|on] [--device auto|cpu|gpu] \
   [--judgments-source saos|juddges-pl-nsa|common-courts|kio ...] \
   [--mcp none|codex|claude|claude-desktop|antigravity|generic] [--mcp-config PLIK] [--package PACZKA ...] \
   [--package-dir KATALOG ...] [--offline] [--non-interactive] [--json]
$P lexscope.py setup --target KATALOG --profile PROFIL [te same wybory] [--mcp-write] \
   [--package PACZKA ...] [--package-dir KATALOG ...] [--dev --dev-trust-key KLUCZ] [--non-interactive] [--json]
$P lexscope.py setup [--dry-run] --target KATALOG --profile PROFIL --release-tag TAG [--release-download] [--dev ...] [--json]
$P lexscope.py setup --target KATALOG [--profile PROFIL] [--text-index local|prebuilt] \
   [--semantic none|small] [--ollama-pull] [--release-tag TAG --release-download | --package-dir KATALOG] ...
$P lexscope.py setup --verify --target KATALOG [--json]
$P lexscope.py setup --repair --target KATALOG [--package PACZKA ...] [--package-dir KATALOG ...] [--dev ...] [--json]
```

`--target` to katalog danych (w planie i diagnostyce domyślnie `data/` obok lexscope.py,
przy instalacji, verify i repair wymagany jawnie) z `releases/ACTIVE`,
`releases/<wydanie>/` i `models/mmlw/`. Gdy aktywne wydanie jest zestawem paczek
([PACKAGES.md](PACKAGES.md)) z katalogiem `model/`, model jest sprawdzany tam. Globalne `--release` wskazuje inne wydanie do
sprawdzenia, `--model` inny katalog modelu, a `--db` indeks próbki (domyślnie `data/law.sqlite`).
Bez `--json` wynik jest krótkim tekstem po polsku. Z `--json` na stdout trafia dokładnie
jeden obiekt JSON.

## Polecenia

- **status**: wydania w `releases/` (aktywne, starsze, data i liczby z `sync.json`, stan budowy
  z `pipeline/state.json`), stan każdego indeksu i komponentu oraz próbki. Zawsze kod 0, jeśli
  udało się odczytać.
- **doctor**: to, co status, oraz system, architektura, Python i `requires-python`, SQLite z FTS5,
  pakiety z `pyproject.toml` (podstawowe i extras, z metadanych bez importu), uv, zapisywalność
  katalogu docelowego (`os.access`, bez próbnego zapisu), wolne miejsce, RAM, GPU. GPU wykrywa
  sterownik NVIDIA (`/proc/driver/nvidia`) albo `nvidia-smi`, bez torcha. Brak GPU to
  informacja, nie problem: zapytania liczy ONNX na CPU.
- **setup --dry-run**: plan instalacji dla wybranych opcji, bez żadnej zmiany.
- **setup** (bez `--dry-run`), **setup --verify**, **setup --repair**: instalator, niżej.

## Stany indeksów

`ok`, `missing`, `incomplete` (pusty plik, brak nagłówka SQLite, plik krótszy niż rozmiar
w nagłówku, pozostały `-journal`, `.<nazwa>.<pid>.tmp` lub `<nazwa>.tmp`, brak oczekiwanej
tabeli, wektory bez zatwierdzonego manifestu albo z brakującym blokiem, model z brakującym
plikiem runtime), `unreadable` (SQLite odmawia odczytu). Komponent jest `complete`, `partial`
albo `missing`. Wektory sprawdzane są tylko po rozmiarach plików (`vecstore.read_space`),
model po rozmiarach plików runtime z manifestu bez liczenia SHA-256. Pełną kontrolę dają
`release verify`, `vecstore check` i `verify_model`.

| Indeks | Plik | Komponent |
|---|---|---|
| acts, units, lookup, relations, references | `*.sqlite` wydania | acts |
| findings | `findings.sqlite` | findings |
| versions, identity, notices | `*.sqlite` wydania (+ katalog `notices/` w pomiarze) | history |
| vectors | `vectors/` wydania | vectors |
| model | `models/mmlw/` w katalogu docelowym albo `--model` | model |

## Profile i wybory

| Profil | Komponenty | Orzeczenia |
|---|---|---|
| basic (domyślny) | acts, findings | niedozwolone |
| extended | acts, findings, history | niedozwolone |
| research | jak extended | tylko z jawnym `--judgments-source` |
| manual | `--component` (powtarzalne), z dołączonymi zależnościami | tylko z jawnym `--judgments-source` |

- Orzeczenia nigdy nie wynikają z profilu. Research bez źródła nie wybiera orzeczeń i dodaje
  ostrzeżenie `judgments_not_selected`. `--judgments-source` w basic lub extended oraz
  `--component judgments` bez źródła kończą się błędem użycia (kod 2).
- `--embeddings off` (domyślnie): tylko FTS5. `on`: dołącza model i wektory. `auto`: włącza,
  gdy model jest lokalnie kompletny i extra `semantic` zainstalowane, inaczej zostaje `off`
  i podaje powody. `--device auto|cpu|gpu`: zapytania zawsze na CPU, GPU tylko do budowy
  wektorów. `gpu` bez wykrytego GPU blokuje plan.
- Gdy model i wektory są zainstalowane, `installation.embeddings_compat` podaje wynik
  `tools.embeddings.compatibility`: model, rewizję, wagi, format, wymiar, tokenizer i związanie
  z `units.sqlite`. Przy niezgodności plan ma ostrzeżenie `embeddings_incompatible`, a
  `plan.embeddings.compatibility` listę problemów. Wyszukiwanie z `--embeddings auto` wraca
  wtedy do FTS5 (MODEL.md).
- `--package PACZKA` (powtarzalne) i `--package-dir KATALOG` (archiwa `.tar`, `.tar.gz`,
  `.tgz`, `.tar.xz` i rozpakowane katalogi paczek bezpośrednio w katalogu) czytają manifest
  lokalnej paczki bez rozpakowania. Na komponent wybierana jest najnowsza paczka (pole
  `created`), pozostałe trafiają do `packages_ignored` z powodem. Komponent dostaje rozmiary
  z manifestu, źródło `local_package` ze stanem podpisu i krok `install_<id>` ze stanem
  `planned` (PACKAGES.md). Paczka `code` jest tylko odnotowana w `packages_ignored` (N07).
- Komponent kompletny, którego aktywna paczka ma inny manifest niż podana, dostaje akcję
  `update`. Komponent z zestawu paczek jest oceniany wobec własnego manifestu (pliki
  i rozmiary), więc indeks, którego paczka nie zawiera (np. `notices.sqlite` bez pdftotext),
  nie robi z niego `partial`.
- `--mcp` dodaje krok `configure_mcp` o stanie `planned` i podgląd wpisu w `plan.mcp.preview`
  (TOML dla codex, JSON `mcpServers` dla pozostałych) z plikiem `plan.mcp.config_path`:
  `--mcp-config PLIK` albo domyślny z HOME i APPDATA (codex `$CODEX_HOME/config.toml` lub
  `~/.codex/config.toml`, claude `~/.claude.json`, claude-desktop
  `claude_desktop_config.json` w Windows i macOS, antigravity
  `~/.gemini/config/mcp_config.json`, generic brak; [agents/clients.md](agents/clients.md)). Plan nigdy nie zapisuje
  konfiguracji. Instalator zapisuje ją tylko z `--mcp-write` (N07, niżej).
- Nie podane parametry trafiają do `plan.choices.defaults`.

## Indeks tekstowy i wyszukiwanie semantyczne (B03, B05)

- `--text-index local` (domyślnie): `lookup.sqlite` powstaje lokalnie, bez pobierania.
  `prebuilt`: podpisany komponent `lookup` wydania, gdy jest; inaczej budowa lokalna
  z ostrzeżeniem `text_index_local`. Pomiary i decyzja: PACKAGES.md.
- `--semantic none|small`: indeks Qwen instalacji. Działa przy pierwszej instalacji
  i na istniejącej instalacji: bez `--profile` setup przyjmuje zainstalowane komponenty
  (profil manual, `selected_by` z zestawu) i zajmuje się tylko indeksem. Wybór zapisuje się
  w `<target>/lexscope-config.json`; `setup` bez `--semantic` używa zapisanego wyboru.
  `none` tylko zmienia wybór (pliki zostają), ponowne `small` nie pobiera, gdy indeks jest
  zainstalowany. Źródło: `--release-tag TAG` (zgoda `--release-download`) albo katalog
  wydania w `--package-dir`. Profil basic nigdy sam nie wybiera indeksu.
- `--ollama-pull`: zgoda na pobranie brakującego modelu przez lokalne Ollama. Bez niej brak
  modelu daje ostrzeżenie `semantic_model_not_ready` i kod 0 (z `--require-embeddings` 4),
  wyszukiwanie działa tekstowo.
- Plan: `plan.text_index`, `plan.semantic` (`requested`, `selected_by`, `stored_choice`,
  `installed`), komponent `qwen-small` z rozmiarami transferu, po instalacji i szczytu,
  krok `semantic_qwen-small` (`planned`, `keep`, `unavailable`, `offline`) albo
  `semantic_off`. Wykonanie: `execution.semantic` (`install`, `model.state`: ok, missing,
  digest_mismatch, unreachable, invalid_host, pull_failed), `execution.network.semantic_download_bytes`.
  Stan modelu sprawdza dopiero wykonanie (jedno `/api/tags` lokalnego Ollama).
- Kreator pyta o wyszukiwanie semantyczne tylko, gdy jest wydanie (tag albo katalog wydania)
  lub zapisany wybór, potem o zgodę na pobranie modelu.
- `--verify` obejmuje aktywny indeks (`verify.semantic`, uszkodzone części). `--repair`
  naprawia go z katalogu wydania (`--package-dir`) albo z `--release-tag TAG
  --release-download`, pobierając tylko uszkodzone części. Uszkodzona kopia zostaje.
- Kody: kod 5 dla odrzuconych części lub obcej bazy (nic nie aktywowano), 6 dla przerwanego
  pobierania (to samo polecenie wznawia, pobrane części zostają), 4 dla braku miejsca.

## Rozmiary, licencje, pochodzenie

Każdy komponent ma `sizes.transfer`, `sizes.unpacked` i `sizes.peak_update` w postaci
`{bytes, status, reason|source}`. Paczki nie są jeszcze opublikowane, więc prawie wszystkie
rozmiary to `bytes: null`, `status: "unknown"` z powodem. Znane są suma plików runtime modelu
z `tools/model_manifest.json` oraz rozmiary z manifestu paczki podanej przez `--package`. Rozmiar istniejącej lokalnej kopii trafia osobno
do `measured_locally` z `basis: "measured_locally"`. Nie jest rozmiarem paczki i nie zastępuje
nieznanych wartości. Sumy w `plan.totals` mają `bytes: null`, gdy któryś składnik jest
nieznany, oraz `known_bytes` i listę `unknown_components`. Ocena miejsca `plan.disk.verdict`:
`insufficient`, gdy już znane wymagania przekraczają wolne miejsce, `unknown`, gdy części
rozmiarów brak, `ok` w pozostałych przypadkach. Pole `source` ma `status: "not_published"`
albo `"not_implemented"` i `url: null`. Wyjątek to model (S08): `status: "producer_download"`,
`url` przypiętej rewizji u producenta, lista plików z SHA-256 i rozmiary z
`tools/model_manifest.json` ([MODEL.md](MODEL.md#instalacja-modelu-przez-setup-s08)). Licencje i pochodzenie pochodzą z katalogu. Brak
zweryfikowanych warunków jest tam zapisany wprost.

## Kody zakończenia

| Kod | Nazwa | Znaczenie |
|---:|---|---|
| 0 | `ok` | Raport, plan lub instalacja gotowe, nic nie blokuje |
| 1 | `error` | Nie udało się sprawdzić albo zapisać, np. `--release` nie jest katalogiem, błąd I/O |
| 2 | `usage` | Błędny lub brakujący parametr. Z `--json` obiekt `error` z polem `parameter`, także dla błędów argparse |
| 3 | `blocked` | doctor znalazł problem, plan nie może się wykonać w tym środowisku (miejsce, zapis, Python, FTS5, brak GPU przy `--device gpu`, brak pakietów w trybie offline) albo verify nie ma czego sprawdzić. Nic nie zmieniono |
| 4 | `partial` | Wykonano to, co było dostępne. Część wybranych komponentów nie ma lokalnej paczki ani opublikowanego źródła, albo krok zależności trzeba wykonać ręcznie. Dla modelu: zgoda na pobranie była, ale transfer się nie udał (wznowienie tym samym poleceniem), brak środowiska do eksportu ONNX, wektory niezgodne z modelem lub tekstem, albo brak modelu lub wektorów przy `--require-embeddings` |
| 5 | `integrity` | Paczka odrzucona (podpis, ścieżki, SHA-256, SQLite, także paczka starsza niż aktywna bez `--allow-downgrade`) albo verify znalazł uszkodzenie. Także model odrzucony: inna rewizja, suma SHA-256, rozmiar, próbka ONNX |
| 6 | `interrupted` | Przerwano (Ctrl+C). To samo polecenie wznawia pracę |
| 7 | `cancelled` | Kreator nie dostał potwierdzenia. Nic nie zmieniono |

Opcjonalny model i wektory bez źródła (brak `--model-download`, `--model-dir` albo paczki,
także przy `--offline`) nie zmieniają kodu. Instalacja kończy się kodem 0 z ostrzeżeniem
`model_not_installed` (lub `optional_vectors_skipped`) w `execution.warnings`, na stderr
i w `plan.optional_missing`. FTS5 działa. Kod 4 daje dopiero `--require-embeddings`.

W `setup --dry-run` ostrzeżenia, informacje i niedostępne źródła nie zmieniają kodu (0).
Opisują je `plan.unavailable` i `plan.blocked_by`. Kod 4 daje dopiero wykonanie.

## Instalator (N05)

Jeden plan dla człowieka i agenta. Docelowy przykład (po instalacji programu `lexscope`,
w repozytorium `.venv/bin/python lexscope.py`):

```sh
lexscope setup --profile extended --embeddings auto --device auto --mcp codex \
  --target ~/lexscope-dane --package-dir ~/paczki --non-interactive --json
```

- **Kreator.** Gdy stdin i stdout są terminalami i nie podano `--non-interactive` ani
  `--json`, setup pyta po polsku o katalog, profil, komponenty (manual), źródła orzeczeń
  (research, manual), embeddingi, urządzenie, klienta MCP, katalog paczek i tryb offline.
  Podane flagi są odpowiedziami domyślnymi. Odpowiedzi stają się flagami, które przechodzą
  przez ten sam parser, `choices_from_args` i `build_plan`. Plan kreatora jest więc równy
  planowi z tych flag (test). Przed zmianą kreator pokazuje plan z rozmiarami i licencjami,
  polecenie bez pytań i pyta `Wykonać ten plan? [t/N]`. Domyślnie nie.
- **Bez pytań.** `--non-interactive`, `--json` albo brak terminala. Proces i jego podprocesy
  mają stdin z `/dev/null` oraz `NO_COLOR=1`, `PAGER=cat`, `GIT_PAGER=cat`,
  `GIT_TERMINAL_PROMPT=0`, `PIP_NO_INPUT=1`, `UV_NO_PROGRESS=1`. Bez kolorów i sterowania
  kursorem. Na stdout dokładnie jeden obiekt JSON (z `--json`) albo raport tekstowy, postęp
  na stderr. Brak wymaganego parametru to kod 2 z nazwą w `error.parameter`, nigdy pytanie.
  Instalacja wymaga `--target` i `--profile`. Verify i repair wymagają `--target`.
- **Wydanie danych (S10).** `--package-dir` z `lexscope-release.json` instaluje wydanie
  przez jego podpisany manifest. `--release-tag TAG` czyta manifest i podpis wydania
  z GitHub Releases projektu (adres tylko z `tools/project.json`), pokazuje plan
  z rozmiarami z manifestu i pobiera paczki dopiero po `--release-download` albo
  potwierdzeniu w kreatorze. Nigdy z `--offline` (kod 2). Wydanie testowe (`signing: dev`)
  daje ostrzeżenie `release_dev_signed`. Kolejność weryfikacji i kody: PACKAGES.md.
  To jedyny krok setup, który łączy się z siecią poza modelem (`--model-download`).
  Odbywa się przed wykonaniem planu, a samo wykonanie nadal blokuje sieć.
- **Wykonanie** tylko z lokalnych paczek przez `tools/packages.install` (podpis przed
  zaufaniem, ścieżki, SHA-256, SQLite, atomowa aktywacja, poprzednie wydanie zostaje).
  Reguły zaufania bez zmian: dopóki nie ma klucza produkcyjnego, paczka przechodzi tylko z
  `--dev --dev-trust-key KLUCZ` albo `--dev --dev-allow-unsigned`. Komponent bez lokalnej
  paczki dostaje krok `unavailable` z powodem. Nic nie jest pobierane. Podczas wykonania
  każde połączenie sieciowe jest blokowane (`execution.network.attempts`), więc `--offline`
  niczego tu nie zmienia poza planem. Kroki `install_dependencies` i `install_extras`
  (uv, sieć) są tylko opisane (`manual`). `configure_mcp` daje podgląd
  (`execution.mcp.preview` z targetem instalacji), a z `--mcp-write` po instalacji
  scala wpis z plikiem klienta jak `lexscope mcp-config --write` (sekcja
  [Konfiguracja klienta MCP](#konfiguracja-klienta-mcp-n07)). Odmowa zapisu (nieczytelny plik)
  daje krok `manual` z `code` i kod 4, plik zostaje bez zmian. Krok orzeczeń (N08, P06)
  istnieje tylko w profilu `research` lub `manual` po jawnym `--judgments-source`. Pokazuje
  stan wybranych źródeł z `tools/judgment_sources.json` (`experimental` z poleceniem
  `lexscope sync judgments … --plan` jako `manual`, albo `unavailable`) i niczego nie pobiera.
  Podstawowa instalacja nie ma kroku orzeczeń i nie łączy się z portalami sądowymi. Źródło
  z niezweryfikowanymi warunkami jest eksperymentalne: kreator oznacza je jako
  `EKSPERYMENTALNE`, a pobranie wymaga osobnego `lexscope sync judgments` z
  `--accept-unverified-terms ŹRÓDŁO` ([JUDGMENTS.md](JUDGMENTS.md)).
- **Model (S08).** Jedyny krok, który może użyć sieci, i to tylko po jawnym
  `--model-download` (wymaga `--embeddings on` albo `--component model`, zakazane w basic
  i z `--offline`, kod 2). Wykonuje się po paczkach, poza blokadą sieci, wyłącznie do
  producenta w przypiętej rewizji. `--model-dir KATALOG` weryfikuje lokalną kopię bez sieci,
  a `--model-python PY` wskazuje interpreter z torch do eksportu ONNX. Wynik jest w
  `execution.model` (`download.files[].status`: `downloaded`, `resumed`, `present`, `checks`).
  `execution.embeddings_check` podaje zgodność wektorów z modelem i tekstem, a
  `execution.network.model_download` mówi, czy był transfer. Szczegóły, kontrole i test
  właściciela na Windows: [MODEL.md](MODEL.md#instalacja-modelu-przez-setup-s08).
- **Dane użytkownika.** Instalator pisze tylko `packages/`, nowe `releases/pkg-*`,
  `releases/ACTIVE` z dziennikiem i plik stanu. Niczego nie usuwa. Komponenty zainstalowane,
  lecz niewybrane, zostają (`left`). Gdy nie ma nic do wykonania, nie tworzy nawet katalogu.
- **Wznowienie.** `<target>/lexscope-setup-state.json` zapisuje każdy krok (`running`,
  `done`, `failed`, `interrupted`). Plan powstaje przy każdym uruchomieniu z rzeczywistego
  stanu katalogu, więc ukończone komponenty dostają `keep` bez żadnej pracy, a krok przerwany
  w połowie jest wykonywany od nowa. `package install` jest idempotentne i usuwa pozostałości
  `.staging-*`, także po zabitym procesie. Przy tym samym zestawie wyborów
  `execution.resumed` podaje poprzedni stan, kroki w połowie i kroki ukończone.
- **Druga instalacja** tych samych paczek nic nie rozpakowuje, nie liczy sum, nie zmienia
  `ACTIVE` ani pliku stanu (test porównuje rozmiary, czasy i treść plików).
- **`--verify`** liczy SHA-256 każdego pliku aktywnego zestawu w magazynie paczek wobec jego
  manifestu, sprawdza, czy pliki wydania są tymi samymi dowiązaniami (albo mają tę samą
  sumę), i uruchamia `PRAGMA quick_check` w trybie tylko do odczytu. Wynik `verify.state`:
  `ok`, `damaged` (kod 5), `not_installed`, `not_package_release` (wydanie z `release build`,
  użyj `release verify`), `release_missing` (kod 3). Po każdej instalacji wykonywany jest
  tańszy wariant bez sum (rozmiary i dowiązania).
- **`--repair`** naprawia tylko uszkodzone komponenty. Brak pliku w wydaniu przy zdrowym
  magazynie: nowe złożenie z magazynu. Uszkodzony magazyn: wymaga tej samej paczki (ten sam
  manifest); uszkodzone wersje przenosi do `packages/.previous/<komponent>/`, instaluje
  paczkę ponownie, składa nowe wydanie `pkg-….repair-<czas>`, przełącza `ACTIVE` atomowo
  i zmienia nazwę uszkodzonego wydania na `pkg-….damaged-<czas>`. Nic nie jest usuwane.
  Bez paczki komponent ma akcję `unavailable` (kod 4). Gdy uszkodzone akty uniemożliwiają
  otwarcie nowego złożenia, `ACTIVE` się nie zmienia (`repair.release.switched: false`).

## JSON

Wspólna koperta: `{schema: "lexscope-setup-1", command, exit_code, ok, ...}`.

- status: `installation`.
- doctor: `environment`, `installation`, `problems`, `warnings`, `info`
  (elementy `{code, message, hint}`).
- setup: `dry_run`, `environment`, `installation` (cel i wybrane wydanie), `plan`,
  `packages_ignored`. Wykonanie dodaje `mode: "install"`, `interactive`,
  `equivalent_command` i `execution`: `state_file`, `resumed`, `steps[]` (`id`,
  `component`, `status`: done, unavailable, manual, preview, failed, interrupted, not_run;
  przy instalacji `version`, `stored`, `written_files`, `linked_files`, `activated`,
  `changed`, `signature`, `redone`), `components{id: installed|updated|repaired|kept|left|
  unavailable|not_selected|not_done}`, `active_release_before`, `active_release`, `verify`,
  `mcp`, `network`.
- verify: `mode: "verify"`, `verify: {state, ok, active_release, hashes, components{id:
  {state, version, manifest_sha256, store_damaged, release_damaged, problems[]}},
  warnings}`.
- repair: `mode: "repair"`, `verify` (po naprawie), `repair: {before, actions{id: {action:
  reinstall|relink|unavailable, moved_aside[], stored, reason?}}, release: {active,
  previous_kept, switched} | {switched: false, error}, network}`.
- błąd: `error: {code, message, parameter?}` (code: usage, error, integrity, cancelled,
  interrupted).

`environment`: `os`, `python` (`version`, `required`, `ok`), `sqlite` (`version`, `fts5`),
`dependencies` (`core[]`, `extras{nazwa: {installed, packages[]}}`), `tools.uv`, `target`
(`path`, `exists`, `writable`, `will_create`, `checked_path`), `disk` (`free_bytes`,
`total_bytes`), `memory` (`total_bytes`, `available_bytes`, `method`), `gpu` (`detected`,
`devices[]`, `method`, `note`).

`installation`: `target`, `marker`, `active_release`, `release`, `release_source`
(`--release`/`ACTIVE`/null), `release_info`, `releases[]`, `sample`, `indexes{nazwa: {path,
bytes, state, reason?, note?}}`, `components{id: {state, indexes, measured_locally}}`.

`plan`: `choices`, `embeddings` (`requested`, `resolved`, `reasons`), `device`, `components[]`
(`id`, `selected`, `selected_by`, `installed_state`, `installed_package`, `action`: install,
update, repair, keep, leave, skip, `source`, `licence`, `provenance`, `sizes`,
`measured_locally`), `judgments`, `mcp` (`client`, `status`, `writes_config`,
`server`, `preview`, `config_path`, `config_location`), `totals`, `disk`, `steps[]` (`id`, `command`,
`status`, `network`, `package?`), `unavailable`, `can_execute` (brak problemów środowiska),
`executable_steps`, `blocked_by` (`problems`, `sources_not_published`), `problems`,
`warnings`, `ok`. `choices` nie zawiera trybu pytań, tylko wybory, w tym `packages`.

Plan buduje czysta funkcja `build_plan(env, installation, choices, catalogue)`. Kreator
i flagi wywołują ją z tymi samymi danymi. Komponent zainstalowany, lecz niewybrany, ma akcję
`leave`. Plan nigdy nie usuwa danych.

## Konfiguracja klienta MCP (N07)

```sh
$P lexscope.py [--release WYDANIE | --db BAZA] \
   mcp-config codex|claude|claude-desktop|antigravity|generic \
   [--target KATALOG] [--config PLIK] [--name lexscope] [--write [PLIK]] [--check] [--json]
```

Bez `--write` tylko podgląd: `mcp.snippet` (dokładny wpis), `mcp.config_path` i `mcp.state`
(`missing_file`, `would_change`, `unchanged`, `refused` z powodem, `no_path`). Serwer: globalne
`--release`, inaczej aktywne wydanie z `--target`, jawne `--db`, `data/releases/ACTIVE`,
na końcu próbka. Wpis to `{command, args}`: interpreter, z którego uruchomiono polecenie,
i `lexscope.py --target KATALOG mcp` (od B06; serwer rozwiązuje `releases/ACTIVE` przy
starcie), a bez `--target` `lexscope.py --release WYDANIE mcp`. Bez `env` i sekretów.
Istniejący pojedynczy wpis LexScope pod inną nazwą jest aktualizowany w miejscu, obcy serwer
o nazwie `lexscope` daje odmowę `name_taken` (kod 3), kilka wpisów LexScope daje ostrzeżenie
i `other_lexscope_entries`. `client_app` przypomina o ponownym uruchomieniu aplikacji.
Wykrycie klientów i problemy wpisów: `lexscope.py clients [--target KATALOG] --json`.
Test CLI i prawdziwej sesji stdio: `lexscope.py selftest --target KATALOG --json`.
Odinstalowanie tylko własnych plików i wpisów: `lexscope.py uninstall --target KATALOG
(--dry-run | --yes) --json` (INSTALL.md). Kod: [tools/mcp_config.py](tools/mcp_config.py),
testy: test_mcp_config.py (tymczasowy HOME), test_installer.py (`TestMcpWrite`).

`--write`:

- codex: TOML, tabela `[mcp_servers.<name>]` z `command` i `args`, dopisana na końcu pliku
  albo podmieniona w miejscu. Reszta tekstu, z komentarzami, zostaje. claude,
  claude-desktop, antigravity i generic: JSON `{"mcpServers": {name: {...}}}`, plik zapisany
  ponownie z wcięciem 2 i tą samą kolejnością kluczy, pusty plik to pusta konfiguracja.
  `--write PLIK` działa jak `--config PLIK --write` (różne pliki w obu opcjach: kod 2).
  generic, a na Linuksie także claude-desktop, nie mają domyślnego pliku i zapisują tylko
  z jawną ścieżką.
- Istniejący wpis o tej nazwie zachowuje własne dodatkowe klucze (np. `env`, limity czasu).
  Zmieniają się tylko `command` i `args`.
- Wynik jest ponownie parsowany i porównywany z oryginałem plus jednym wpisem. Każda inna
  różnica oznacza odmowę. Odmowa (kod 3, `write.code`): `unparsable` (TOML lub JSON
  niepoprawny, np. JSON z komentarzami, inne kodowanie niż UTF-8), `unexpected_shape`,
  `unsupported_layout` (wpis jako tabela inline, klucze z kropką, podtabela
  `[mcp_servers.<name>.env]`), `unsupported_value`, `not_a_file`, `changed_meanwhile` (plik
  zmienił się w trakcie). Plik zostaje wtedy bez zmian, bez kopii i pliku tymczasowego.
- Przed zmianą kopia `<plik>.lexscope-backup-<czas UTC>` obok (`shutil.copy2`). Zapis do pliku
  tymczasowego w tym samym katalogu, `fsync`, `os.replace`. Uprawnienia pliku zostają, nowy
  plik ma 0600. Dowiązanie symboliczne zostaje, zmienia się plik docelowy.
- Ten sam wpis drugi raz: `write.status: "unchanged"`, bez zapisu i bez kopii.
- `--check` uruchamia serwer dokładnie według wpisu, pobiera listę narzędzi i rozłącza
  (`check.ok`, `check.tools`). Błąd uruchomienia to kod 1.

Kody jak w tabeli wyżej: 0, 1 (I/O, `--check` nieudany), 2 (`error.parameter`), 3 (odmowa).
Błędy argparse z `--json` są tu tekstem na stderr (kod 2).

## Planowane, jeszcze niedziałające

Klucz produkcyjny nie istnieje, więc każde wydanie danych jest testowe i instalator
przyjmuje je tylko z `--dev --dev-trust-key`. Wydania z GitHub Releases (`--release-tag`)
sprawdzono wyłącznie na lokalnej atrapie serwera. Nie działają: instalacja zależności przez uv z instalatora
i uruchamianie z paczki `code`. Instalator nie będzie pobierał orzeczeń: to osobne,
dobrowolne `sync judgments` (P06), sprawdzone tylko na atrapach. Polecenia Windows i macOS
w INSTALL.md i agents/ nie są sprawdzone. Kroki o stanie `source_not_published` albo
`not_implemented` niczego nie robią.

Przerwanie (sprawdzone w N12 sygnałami SIGINT i SIGKILL w trakcie aktualizacji): `ACTIVE`
zostaje przy poprzednim wydaniu albo wskazuje już kompletne nowe, `setup --verify` daje `ok`,
wyszukiwanie działa, a pozostały `packages/.staging-*` usuwa następne uruchomienie. Ctrl+C
w pierwszych ułamkach sekundy, zanim instalator wystartuje, kończy Pythona bez obiektu JSON
(kod sygnału zamiast 6). Ctrl+C tuż po przełączeniu `ACTIVE` daje kod 6, choć nowe wydanie
jest już aktywne. W obu przypadkach to samo polecenie kończy pracę.

Ograniczenia instalatora: repair nie naprawia wydania z `release build` (tylko zestawy
paczek), nie odtwarza zniknięcia całego aktywnego katalogu (wtedy `package rollback`)
i wymaga dokładnie tej samej paczki. Verify sprawdza aktywny zestaw, a repair także inne
wersje naprawianego komponentu w magazynie. Kreator nie pyta o flagi `--dev`; przyjmuje je
z wiersza poleceń.

Ograniczenia: wersje pakietów porównywane są tylko z obecnością. Specyfikator wersji nie jest
sprawdzany, poza `requires-python` w formie `>=X.Y`. GPU wykrywane jest tylko dla NVIDIA.
Dostępny RAM odczytywany jest w Linuksie i Windows. W innych systemach najwyżej całkowity (sysconf), inaczej null z powodem. Pomiar
`measured_locally` liczy pliki z twardymi dowiązaniami w całości.

## Testy na trzech systemach (przygotowane, nie uruchomione)

Rzeczywiście uruchomiono tylko Linuksa x86_64 (N12: klon, ZIP, praca offline, kreator, agent,
WWW, aktualizacja i powrót). Windows i macOS nie były uruchamiane.
Przygotowany, **nigdy nieuruchomiony** plan CI to [.github/workflows/ci.yml](.github/workflows/ci.yml):
macierz `ubuntu-latest`, `macos-latest` (Apple Silicon, bo onnxruntime w uv.lock nie ma kół dla
macOS x86_64), `windows-latest` z Pythonem 3.11 i 3.12, kroki Ruff, unittest, `node --check`
i testy `web/route.test.js`, `tools/smoke.py` oraz `release export --run-outside current`.
Bez sekretów i z uprawnieniem tylko do odczytu repozytorium. Przed włączeniem przypnij akcje
do pełnych SHA.

`python tools/smoke.py [--json]` to przenośny test działającej instalacji: doctor, próbka
w katalogu tymczasowym (`--db`), search, get, jedna sesja MCP stdio i `setup --dry-run` do
tymczasowego `--target`. Używa tylko interpretera, którym go uruchomiono, bez powłoki i sieci.

Znane zagrożenia przenośności (z przeglądu kodu, nie z uruchomienia):

- Wyjście JSON z `ensure_ascii=False` na stdout. W Windows przy przekierowaniu (agent, potok)
  Python koduje stdout w stronie kodowej systemu, więc polskie znaki mogą skończyć się
  `UnicodeEncodeError`. Obejście do czasu poprawki: `PYTHONUTF8=1`.
- `tools/vecstore.py` (blokada budowy wektorów) importuje `fcntl` bez zamiennika.
- `tools/pipeline.py` (blokada bez `fcntl`) sprawdza żywotność posiadacza przez
  `os.kill(pid, 0)`, co w Windows kończy proces zamiast go sprawdzić.
- Zmiana nazwy katalogu wydania przy repair i `os.replace` znacznika `ACTIVE` lub konfiguracji
  klienta mogą w Windows zawieść, gdy inny proces trzyma plik otwarty.
- `os.access` w doctor nie widzi list ACL Windows, zapisywalność może być zawyżona.
- Część narzędzi deweloperskich (ewaluacja, OCR, pomiary) czyta i pisze tekst bez jawnego
  kodowania. Ścieżka instalacji, paczek, planu i wektorów ma już jawne UTF-8 (N12).
