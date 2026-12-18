# Paczki danych i modeli (N06)

Kod, akty, znaleziska, historia, model i gotowe wektory są osobnymi paczkami. Każdą można
zbudować, sprawdzić, zainstalować i wycofać niezależnie. Kod: [tools/packages.py](tools/packages.py),
klucze: [tools/package_keys.json](tools/package_keys.json), testy: test_packages.py.

**Stan publikacji.** Żadna paczka nie jest opublikowana. Nie ma adresu pobrania ani klucza
produkcyjnego: pole `production` w `tools/package_keys.json` ma `status: "not_yet_published"`
i `public_key: null`. Dlatego instalator poza testami odrzuca każdą paczkę, chyba że podasz
`--dev` z jawnym `--dev-trust-key` albo `--dev-allow-unsigned`. Działa budowa z lokalnego
wydania, weryfikacja i instalacja z lokalnego katalogu lub archiwum, wycofanie oraz rozmiary
w `setup --dry-run --package`. Instalator `setup` wykonuje plan z lokalnych paczek, z tymi
samymi regułami zaufania (`--dev`, SETUP.md). Od S10 instaluje też całe wydanie danych
z lokalnego katalogu albo z GitHub Releases projektu (sekcja [Wydanie danych](#wydanie-danych-i-github-releases-s10)).
Przetestowano to wyłącznie na lokalnej atrapie serwera. Każde dzisiejsze wydanie jest
testowe (`"signing": "dev"`).

## Polecenia

```sh
P=.venv/bin/python; R=data/releases/2026-12-15
$P lexscope.py package build "$R" --component acts --version 2026-12-15 --out /inny/katalog/acts.tar --sign-key KLUCZ.pem
$P lexscope.py package build "$R" --component vectors --version V --out vec.tar --model-dir data/models/mmlw --unsigned
$P lexscope.py package build "$R" --component model --version V --out model.tar --model-dir data/models/mmlw --unsigned
$P lexscope.py package build "$R" --component acts --version 2 --out acts-2.tar --base acts-1.tar --sign-key KLUCZ.pem   # delta
$P lexscope.py package build "$R" --component findings --version V --out f.tar --public-findings PUBLIC.sqlite --approvals A.json --sign-key KLUCZ.pem
$P lexscope.py package build "$R" --component acts --dry-run --json         # tylko rozmiary (stat), nic nie liczy ani nie zapisuje
$P lexscope.py package verify acts.tar [--dev --dev-trust-key HEX] [--json]  # podpis, ścieżki, SHA-256, bez zapisu
$P lexscope.py package install acts.tar [--target KATALOG] [--dev --dev-trust-key HEX] [--integrity-check] [--allow-downgrade] [--json]
$P lexscope.py package status [--target KATALOG] [--json]
$P lexscope.py package rollback [--target KATALOG] [--to KATALOG_WYDANIA|NAZWA]   # NAZWA jak w releases/ACTIVE
$P lexscope.py package sources             # jak odtworzyć każdą paczkę ze źródeł
$P lexscope.py package release-manifest --packages KATALOG --version 0.1.0-beta.1 --sign-key KLUCZ.pem --out KATALOG [--tag v0.1.0-beta.1] [--min-code-version 0.1.0]
$P lexscope.py package release-verify KATALOG [--dev --dev-trust-key HEX] [--json]   # manifest, podpis, każda paczka
$P lexscope.py package public-key --sign-key KLUCZ.pem   # key_id i część publiczna do package_keys.json
```

`--target` to katalog danych (domyślnie `data/`), ten sam co w `setup` i `doctor`. `--format`
budowy: `tar` (domyślnie), `tar.gz`, `tar.xz` albo `dir`. Instalator przyjmuje katalog
i każde z tych archiwów. Klucz prywatny Ed25519 w PEM (PKCS#8) dostarcza osoba budująca.
Lexscope nigdy go nie generuje ani nie przechowuje. Kody zakończenia: 0 ok, 1 błąd
wejścia lub I/O, 2 błędny parametr, 3 paczka odrzucona (podpis, ścieżki, sumy, SQLite,
zgodność). Z `--json` stdout to jeden obiekt `{schema: "lexscope-package-cli-1", command,
status, ...}`, postęp idzie na stderr.

## Komponenty i odtwarzanie ze źródeł

| Paczka | Pliki (ścieżki w złożonym wydaniu) | Zależy od | Odtworzenie istniejącymi poleceniami |
|---|---|---|---|
| code | pliki śledzone przez git | | git lub ZIP repozytorium, `uv sync --locked` (N07) |
| acts | `acts.sqlite`, `units.sqlite`, opcjonalnie `identity.sqlite`, `versions.sqlite`, `relations.sqlite`, `sync.json`, `lite.json`. `lookup.sqlite` jest osobnym komponentem lookup albo powstaje lokalnie | |
| lookup | `lookup.sqlite` (FTS5, B03) | acts (ściśle) | `python -m tools.retrieval WYDANIE`, potem `package build WYDANIE --component lookup` | `release build` (SYNC.md), potem `python -m tools.lite build WYDANIE --out LITE` (format lite-1) |
| findings | `findings.sqlite` = publiczny plik z `--public-findings` (nigdy `findings.sqlite` wydania) | acts (luźno) | `python -m tools.public_findings build REKORDY.jsonl --approvals A.json --release NOWE --out PUBLIC.sqlite` (FINDINGS.md, P01) |
| history | opcjonalnie `notices.sqlite`, `references.sqlite` | acts (ściśle) | `release build`, kroki notices, notice_index, references |
| vectors | `vectors/<przestrzeń>/manifest.json`, `keys.npy`, bloki `*.npz` | acts (ściśle), model | `vecstore plan`, `release build --with-vectors` (VECTORS.md) |
| model | `model/encoder.onnx`, `model/tokenizer.json`, opcjonalnie `model/lexscope-model.json` | | pobranie przypiętej rewizji i `tools.convert_model` (MODEL.md, sieć i zgoda) |

**Znaleziska (P01).** Roboczy `findings.sqlite` wydania nigdy nie trafia do paczki. Budowa
`findings` wymaga `--public-findings` i `--approvals`, inaczej kończy się odmową (kod 3) przed
utworzeniem archiwum. Plik jest kopiowany do katalogu tymczasowego, sprawdzany z listą
akceptacji i aktami wydania, a paczka powstaje z tej kopii. Manifest ma
`compat.public_findings`. Instalator odrzuca paczkę znalezisk bez tego znacznika i usuwa
z aktywnego zestawu starsze znaleziska bez niego. Szczegóły i format wejścia: FINDINGS.md.

`package sources --json` zwraca tę samą mapę. Paczka niczego nie buduje. Budowniczy tylko
czyta gotowe wydanie (SQLite w `mode=ro`), odmawia zapisu do katalogu wydania i nigdy nie
nadpisuje istniejącej paczki. Wektory muszą mieć indeks przestrzeni (`vecstore adopt`
dla starego układu). Pakowane są tylko pliki runtime modelu. Wagi `model.safetensors` do
budowy na GPU nie wchodzą do paczki.

"Ściśle" oznacza związanie z bajtami `units.sqlite` i `acts.sqlite`. Wektory zapisują je
w swoim indeksie. `identity.sqlite` sprawdza je przy starcie Explorera. Paczka z innymi
aktami nie może więc działać. Przy aktualizacji aktów taka paczka wypada z aktywnego zestawu
z ostrzeżeniem. Wyszukiwanie hybrydowe wraca wtedy do FTS5. Znaleziska przy niezgodności
zostają, z ostrzeżeniem.

## Publiczne drzewo kodu (N11)

```sh
.venv/bin/python lexscope.py release export --out NOWY_KATALOG [--allow-unreleasable] [--run-outside current|uv]
```

Eksport kopiuje wyłącznie pliki dopasowane do jawnej listy [tools/export_allowlist.json](tools/export_allowlist.json) (wzorzec, składnik, powód). Prywatne instrukcje, dane, bazy, logi i dowiązania zostają w kopii roboczej, a nowe nieznane pliki są tylko wymienione w raporcie. Publiczny AGENTS.md powstaje z szablonu w tools/export_public/. Bazy nie są kopiowane: próbka jest budowana dwa razy od zera i porównywana, znaleziska wychodzą tylko przez `export-public` (FINDINGS.md). Skaner sprawdza surowe bajty plików, także wolne strony SQLite i zagnieżdżone archiwa: bazy znalezisk (roboczą i publiczną; zawsze blokują, także z `--allow-unreleasable`), sekrety, ścieżki domowe i bezwzględne, nazwy hosta, użytkownika i sąsiednich katalogów, adresy e-mail, sygnatury spoza listy `synthetic_signatures`, dowiązania, pliki binarne bez deklaracji. Każde trafienie blokuje eksport i usuwa drzewo. Nierozstrzygnięta licencja lub nieznana licencja składnika czy zależności też blokuje, chyba że podano `--allow-unreleasable`; wtedy drzewo dostaje NOT-RELEASABLE.txt. Brak pliku z `required_files` (LICENSE, NOTICE, SOURCES.md, `tools/project.json`, licencja źródła próbki i jej opis, tekst Apache-2.0) blokuje zawsze. Autor i adres repozytorium z `tools/project.json` są jawne wyłącznie jako oznaczenie: skaner przepuszcza dokładnie te napisy tylko w tym pliku i w blokach `<!-- project:… -->` zgodnych z renderem (`python -m tools.project check`). Poza nimi zgłasza `attribution_outside_config`, nieaktualny lub brakujący blok to `generated_block_stale`. Ścieżki domowe, e-maile, nazwy hosta i sąsiednich repozytoriów blokują także wewnątrz bloków. W drzewie są EXPORT-MANIFEST.json (ścieżka, rozmiar, SHA-256) i PROVENANCE.json (licencje składników i zależności z uv.lock według zainstalowanych metadanych albo dowodów z `dependency_evidence` dla dokładnej wersji, brak danych = unknown; każda zależność ma `distribution`: instaluje ją użytkownik, nie rozpowszechniamy jej). Macierz licencji i pochodzenia: [SOURCES.md](SOURCES.md). Raport report.json leży obok drzewa. `--run-outside` kopiuje drzewo do katalogu tymczasowego i uruchamia tam testy oraz wyszukiwanie w próbce z pustym HOME i hakiem audytu, który zapisuje każdy odczyt spod katalogu nadrzędnego kopii roboczej.

**ZIP i SHA256SUMS** (układ, którego oczekuje INSTALL.md: katalog `lexscope/` w archiwum). `release export` nie tworzy archiwum. Procedura ręczna, sprawdzona w N12 na Linuksie na eksporcie testowym (`--allow-unreleasable`), nie jest wydaniem:

```sh
$P lexscope.py release export --out /tmp/eksport --allow-unreleasable
mkdir /tmp/zip && cp -a /tmp/eksport/tree /tmp/zip/lexscope
(cd /tmp/zip && zip -qrX lexscope-WERSJA.zip lexscope && sha256sum lexscope-WERSJA.zip > SHA256SUMS)
```

Po rozpakowaniu sumy plików zgadzają się z `lexscope/EXPORT-MANIFEST.json`. Dwa kolejne eksporty dały identyczne manifesty. Podpisane wydania kodu są planowane.

## Format

```
lexscope-package.json      manifest (podpisywany bajt po bajcie)
lexscope-package.sig       {schema: lexscope-package-sig-1, algorithm: ed25519, key_id, signature (base64)}
LICENSES/<nazwa>           licencja i pochodzenie: <składnik>.md, NOTICE, SOURCES.md (+ LICENSE w code, Apache-2.0.txt w model)
payload/<ścieżka>          pliki
```

Podpis obejmuje `b"lexscope-package-1\n" + bajty manifestu`. `key_id` to pierwsze 16 znaków
hex SHA-256 surowego klucza publicznego.

Manifest `lexscope-package-1`:

| Pole | Znaczenie |
|---|---|
| `schema`, `format` | `lexscope-package-1`, liczba całkowita. Format nowszy niż obsługiwany jest odrzucany z prośbą o aktualizację Lexscope. |
| `component`, `version` | komponent z tabeli wyżej, wersja `[A-Za-z0-9][A-Za-z0-9._-]{0,63}` |
| `created` | data i czas budowy (UTC). Starsza paczka niż aktywna wymaga `--allow-downgrade`. |
| `scope` | `source` (nazwa wydania), `as_of`, `selected`, `by_kind` z `sync.json` |
| `counts` | liczby wierszy tabel z katalogu setup dla każdego pliku SQLite, dla wektorów `chunks` i `blocks` |
| `files[]` | `path`, `size`, `sha256`, opcjonalnie `from_base: true` (plik z poprzedniej wersji, nie w paczce) |
| `totals` | `files`, `bytes` (po rozpakowaniu), `shipped_bytes` (w paczce) |
| `compat` | `component_schema` (`acts-1` itd.), `sqlite{plik: {user_version, tables}}`, `requires.acts{units.sqlite, acts.sqlite: SHA-256}` dla findings, history i vectors, `public_findings{schema, rules_version, records, approvals_sha256}` dla findings, `model_space` (model, rewizja, format, wymiar, wagi, tokenizer, suma i nazwa przestrzeni) dla vectors i model |
| `base` | przy delcie wersja i SHA-256 manifestu bazowego |
| `licence`, `licence_status`, `provenance` | z `tools/setup_catalogue.json` (kod: MIT, `verified`). `licence_status`: `verified` (kod, MIT), `cc_by_4_0` (opracowanie LexScope na CC BY 4.0 w zakresie praw autora, decyzja 16.12.2026; manifest ma też `licence_id`, `licence_url`, `licence_scope` i `attribution` z `tools/project.json`), `local_only` (model, nie rozpowszechniamy) |
| `notices[]` | `path` (`LICENSES/<nazwa>`), `size`, `sha256` informacji o licencji i pochodzeniu (P05, [SOURCES.md](SOURCES.md)). Pliki leżą obok manifestu, nie w `payload/`, więc są widoczne po rozpakowaniu poza GitHubem. Instalator sprawdza je jak dane, zapisuje w magazynie i dowiązuje do złożonego wydania jako `LICENSES/<składnik>/`. Manifest bez `notices` jest odrzucany. |
| `builder` | narzędzie i wersja Lexscope |

## Kolejność weryfikacji

Każdy krok kończy się przed następnym, który polega na jego wyniku:

1. **Nagłówki archiwum**, bez czytania treści. Odrzucane są: ścieżki bezwzględne, litery dysków,
   `..`, `.`, puste człony, ukośniki wsteczne, NUL. Dozwolone są tylko zwykłe pliki i katalogi,
   więc dowiązania symboliczne, twarde, urządzenia i FIFO są odrzucane zawsze, nie tylko gdy
   wychodzą poza katalog. Odrzucane są też powtórzone nazwy, również po zrównaniu wielkości
   liter. W paczce katalogowej `os.walk` nie podąża za dowiązaniami, a każde dowiązanie lub
   plik specjalny jest błędem.
2. **Podpis** dokładnych bajtów manifestu. Manifest nie jest nawet parsowany przed sprawdzeniem
   podpisu. Brak podpisu, nieznany klucz i zły podpis to trzy osobne komunikaty.
3. **Manifest**: schemat, ścieżki, rozmiary, sumy. Potem zgodność z archiwum: każdy plik
   archiwum musi być w manifeście, każdy plik manifestu w archiwum, a rozmiar z nagłówka musi
   być równy rozmiarowi z manifestu.
4. **Rozpakowanie** do `packages/.staging-…` z sumą SHA-256 liczoną w locie. Zapis przerywa się
   po przekroczeniu rozmiaru z manifestu. Pliki mają zawsze tryb 0644. Plik o tej samej sumie,
   już zainstalowany w innej wersji tego komponentu, jest dowiązywany zamiast rozpakowania.
   Jego bajty w paczce nie są wtedy czytane: uszkodzony plik o sumie już zainstalowanego
   przechodzi instalację (wynik jest poprawny, bo pochodzi ze sprawdzonego magazynu), a
   wykrywa go tylko `package verify` (sprawdzone w N12).
5. **SQLite** otwierane `mode=ro`: nagłówek, `PRAGMA quick_check` (z `--integrity-check` pełny
   `integrity_check`) i obecność tabel z katalogu setup.
6. **Komponent**: spójność indeksu wektorów (`vecstore.read_space`), pliki modelu wobec jego
   manifestu, zależności od aktów. Znaleziska: payload to dokładnie `findings.sqlite`,
   `public_findings.verify_db` (zamknięty schemat, skróty wierszy, znacznik budowniczego,
   brak wolnych stron i plików WAL/SHM) i zgodność z `compat.public_findings` manifestu.
7. **Aktywacja**: wersja przechodzi przez `rename` do `packages/<komponent>/<wersja>-<sha12>/`.
   Złożone wydanie powstaje w stagingu z twardych dowiązań i przechodzi przez `rename`
   do `releases/pkg-<suma zestawu>/`. Musi otworzyć się w tym samym Explorerze, którego używają
   CLI, WWW i MCP. Dopiero potem `releases/ACTIVE` zmienia się atomowo
   (`pipeline.write_marker`, wpis w `ACTIVE.log`).

Pozostałości przerwanej instalacji (`.staging-*`) usuwa następna instalacja pod blokadą
`packages/.lock`. Zmianę `ACTIVE` chroni ta sama blokada co `release promote`.

## Układ instalacji

```
<target>/packages/<komponent>/<wersja>-<sha12>/   lexscope-package.json, installed.json, payload/
<target>/releases/pkg-<suma>/                     twarde dowiązania i packages.json (zestaw wersji)
<target>/releases/ACTIVE, ACTIVE.log              jak przy release promote (SYNC.md)
```

- **Druga instalacja tej samej paczki** czyta tylko nagłówki i manifest. Nie rozpakowuje,
  nie liczy sum treści, nie składa wydania i nie zmienia `ACTIVE` ani `ACTIVE.log`.
- **Wycofanie.** Każda wersja zostaje w magazynie, a każde złożone wydanie na dysku.
  `package rollback` wywołuje `pipeline.rollback`, który wraca do poprzedniego wpisu
  z `ACTIVE.log`. `--to` przyjmuje katalog wydania albo samą nazwę z `releases/ACTIVE`
  (np. `pkg-…`), szukaną w `<target>/releases/`. Ponowna instalacja wycofanej aktualizacji tylko przełącza `ACTIVE`.
  Sprzątanie starych wersji (gc) nie istnieje.
- **Wydanie z `release build`** (np. 2026-12-15) nie jest zestawem paczek. Instalacja aktów
  zaczyna nowy zestaw obok niego. Bez paczki aktów inne paczki są odrzucane. Model bez aktów
  trafia tylko do magazynu, a aktywuje go ponowna instalacja (bez rozpakowania) po aktach.
- **Paczka code** trafia tylko do magazynu. Uruchamianie z niej jest planowane w N07.

## Aktualizacje i tylko zmienione porcje

- Paczka delta (`--base`) zawiera tylko pliki o innej sumie niż w paczce bazowej. Reszta ma
  `from_base: true` i musi już być zainstalowana. Inaczej instalacja jest odrzucana przed
  aktywacją.
- Instalator dowiązuje każdy plik o znanej sumie zamiast go rozpakowywać, także przy pełnej
  paczce. Dla wektorów oznacza to bloki: `vecstore` zapisuje niezmienione bloki bajtowo tak
  samo, więc nowa generacja zajmuje miejsce tylko na zmienione bloki (VECTORS.md).
- Liczenie wektorów dotyczy tylko nowych kluczy fragmentów i odbywa się przy budowie wydania
  (`release build --with-vectors`), nie przy instalacji.
- Szczyt miejsca przy aktualizacji to `shipped_bytes` nowej wersji obok zachowanej poprzedniej.
  Złożenie wydania to tylko dowiązania. Instalator sprawdza wolne miejsce przed rozpakowaniem.

## Podpis: wybór i zaufanie

Ed25519 (RFC 8032) z biblioteki `cryptography`. Była już w `uv.lock` i w `.venv` jako zależność
`mcp` przez `pyjwt[crypto]`. Teraz jest jawną zależnością w `pyproject.toml` (`cryptography>=42`,
`uv add --offline`, lockfile bez nowych pakietów). Własna implementacja krzywej byłaby
zbędnym ryzykiem. Test `TestEd25519` sprawdza bibliotekę na wektorach 1–3 z RFC 8032, 7.1.

Testy podpisują paczki kluczem testowym generowanym w katalogu tymczasowym na czas przebiegu.
Żaden klucz nie jest zapisany w repozytorium. Zaufane klucze publiczne to konfiguracja
w `tools/package_keys.json`. Klucz produkcyjny trzeba wygenerować poza repozytorium, a jego
część publiczną wpisać tam przed pierwszą publikacją. `--dev-trust-key` przyjmuje 64 znaki
hex, base64 albo plik i działa tylko z `--dev`. Instalacja zapisuje w `installed.json`
status podpisu (`verified`, `verified_dev_key`, `unsigned_dev`).

## Wydanie danych i GitHub Releases (S10)

Wydanie danych to katalog albo zasoby jednego wydania GitHub Releases:

```
lexscope-release.json   manifest lexscope-release-1 (podpisywany bajt po bajcie)
lexscope-release.sig    {schema: lexscope-release-sig-1, algorithm: ed25519, key_id, signature}
<paczki>                archiwa tar, tar.gz lub tar.xz wymienione w manifeście
```

Podpis obejmuje `b"lexscope-release-1\n" + bajty manifestu`. To inny kontekst niż przy
paczkach, więc podpisu paczki nie da się użyć jako podpisu wydania i odwrotnie. Wydanie
i jego paczki podpisuje ten sam klucz Ed25519.

| Pole | Znaczenie |
|---|---|
| `schema`, `format` | `lexscope-release-1`, `1`. Nowszy format jest odrzucany. |
| `version`, `tag`, `created` | wersja danych (np. `0.1.0-beta.1`), tag GitHub (domyślnie `v<wersja>`), czas budowy |
| `signing` | `dev` albo `production`. `production` tylko, gdy klucz jest w `tools/package_keys.json` (ustala to builder, nie opcja). |
| `key_id` | klucz podpisu wydania i każdej paczki |
| `project` | `name`, `repository_url` z `tools/project.json`. Inne repozytorium oznacza odrzucenie. |
| `code` | `min_version` (najstarszy kod, który zainstaluje wydanie), `built_with` |
| `semantic{}` | opcjonalne zestawy Qwen (B04), np. `qwen-small`: części, pliki, model, związanie (sekcja [Indeks semantyczny](#indeks-semantyczny-qwen-w-częściach-b04)). Brak pola = brak indeksu (beta.1). |
| `components{}` | dla `acts`, `lookup`, `findings`, `history`, `vectors`: `file`, `size`, `sha256` pliku, `manifest_sha256` manifestu paczki, `key_id`, `version`, `created`, `format`, `unpacked_bytes`, `shipped_bytes`, `licence_status`, `licence_id`. Model i code nie wchodzą do wydania. |
| `counts` | `acts`, `units` z manifestu paczki aktów, `findings` z `compat.public_findings.records` (`null` bez paczki) |
| `licence` | kod MIT, dane CC BY 4.0 z zakresem, status każdego komponentu |
| `totals` | `components`, `transfer_bytes`, `unpacked_bytes` |

Builder `package release-manifest` tylko czyta paczki. Każdą weryfikuje kluczem z
`--sign-key`, także SHA-256 każdego pliku. Odrzuca paczkę podpisaną innym kluczem, dwie
paczki jednego komponentu, model, code i istniejący manifest.

**Instalacja.** `setup --package-dir KATALOG` z `lexscope-release.json` czyta wydanie przez
manifest. Taki katalog musi być jedynym źródłem paczek. `setup --release-tag TAG` pobiera
z `https://github.com/<właściciel>/<repo>/releases/download/<TAG>/<plik>`. Właściciela
i repozytorium wyznacza wyłącznie `repository_url` w `tools/project.json`. Dowolny URL nie
jest przyjmowany. Testy podmieniają tylko początek adresu (`release_dist.TEST_ORIGIN`). Kolejność:

1. Pobranie manifestu (do 1 MiB) i podpisu (do 64 KiB). Tylko HTTPS, przekierowania (do 5)
   wyłącznie na `github.com`, `objects.githubusercontent.com` i
   `release-assets.githubusercontent.com`. Gniazda poza tymi hostami blokuje
   `pipeline.network_policy`.
2. Podpis Ed25519 dokładnych bajtów manifestu przed parsowaniem, z tymi samymi regułami
   zaufania co paczki. Bez klucza produkcyjnego przejdzie tylko `--dev --dev-trust-key`.
3. Schemat, zgodność tagu (manifest przeniesiony pod inny tag jest odrzucany),
   repozytorium, etykieta `signing` wobec klucza (`production` z kluczem dev oznacza
   odrzucenie), `code.min_version` wobec kodu. Wydanie `dev` daje ostrzeżenie
   `release_dev_signed` w planie i na stderr.
4. Plan z rozmiarami transferu z manifestu. Do tego momentu pobrano tylko manifest
   i podpis. `setup --dry-run --release-tag` kończy się tutaj. Paczki są pobierane
   dopiero po zgodzie: `--release-download` albo potwierdzeniu planu w kreatorze. Bez zgody
   kod 3 (`download_consent`). `--offline` z `--release-tag` daje kod 2 przed jakimkolwiek
   połączeniem.
5. Pobranie do `<target>/downloads/releases/<tag>/<plik>.<sha12>.part` z wznowieniem
   (HTTP Range) i limitem rozmiaru z manifestu. Potem SHA-256 całego pliku. Niezgodność
   usuwa plik i daje odmowę (kod 5). W katalogu lokalnym SHA-256 każdego pliku jest liczone
   przed instalacją.
6. `package install` z `expect`: podpis paczki, potem jej manifest (`manifest_sha256`)
   i klucz wobec wpisu wydania (`check_expected`) przed rozpakowaniem. Dalej zwykła
   kolejność paczki i aktywacja.

Pobrany katalog zawiera po instalacji manifest, podpis i paczki. Działa jako lokalne
wydanie dla `setup --package-dir … --offline` i `setup --repair`. Usunąć go można ręcznie.
Kody: 404 albo brak tagu daje kod 3 (`release_not_found`), brak sieci kod 1
(`network_unavailable`), przerwany transfer kod 6 (`download_interrupted`, to samo
polecenie wznawia), odmowa kod 5.

**Wycofanie.** Każda paczka przełącza `ACTIVE` osobno. Aktualizacja wydania tworzy więc
pośrednie kompozycje (np. nowe akty bez historii). Do stanu sprzed aktualizacji wraca
`package rollback --to <nazwa>`. Nazwę podaje `execution.active_release_before` raportu setup.

Procedura klucza produkcyjnego, podpisu i publikacji jest instrukcją właściciela poza
publicznym drzewem. Skrót: klucz poza repozytorium, do `tools/package_keys.json` trafia
tylko część publiczna (`package public-key`). Potem `package build … --sign-key`,
`package release-manifest`, `package release-verify` bez `--dev` i ręczne wysłanie plików
do wydania GitHub. Klucz może być zaszyfrowany hasłem (PKCS#8). Hasło podaje się tylko
w terminalu.

## Format lite-1 (S02)

Paczka aktów beta.1 powstaje z katalogu lite-1 (`python -m tools.lite build ŹRÓDŁO --out LITE`, kontrola `python -m tools.lite check ŹRÓDŁO LITE`). Format zachowuje jedną kopię tekstu:

- `units.sqlite` to plik wydania bez zmian: tekst, ELI, kolejność (`seq`), strony, flagi jakości i nazwa źródłowego PDF. Jest bajtowo identyczny, więc powiązania SHA-256 (identity, wektory, znaleziska) pozostają ważne.
- `acts.sqlite` zawiera tylko tabelę `acts` (tytuł, rodzaj, data wejścia, status i zakres `current`/`history` w `metadata`, skróty PDF i tekstu, flagi) oraz `meta` (`format = lexscope-lite-1`, wydanie, `as_of`). Nie ma w nim starej drugiej kopii tekstu (`versions`, FTS `idx`) używanej przez polecenia próbki `search` i `get`.
- `identity.sqlite` ma trwałe `unit_id` i `revision_id` tylko dla tego wydania. Rewizje wewnętrznych, nigdy nie udostępnionych wydań nie są dołączane. Identyfikatory i `units_sha256` są kopiowane, nigdy liczone na nowo.
- `versions.sqlite`, `relations.sqlite` i `sync.json` są kopiowane, a `lite.json` opisuje format, skróty plików i liczniki.

`lookup.sqlite` (FTS5, także tabela `words_current` dla wydań z historią) powstaje u odbiorcy, chyba że wybrano gotowy komponent lookup (sekcja niżej). Buduje go `tools.packages.local_lookup`, raz na zainstalowaną wersję acts, w `packages/acts/<wersja>/local/`. Budowa idzie w świeżym katalogu `.build-PID`, a plik trafia na miejsce przez rename. Przerwana budowa nie zostawia częściowego indeksu, następne uruchomienie zaczyna od nowa i usuwa resztki. Każda kompozycja (acts, acts + findings, …) dostaje dowiązanie do tego samego pliku. Domyślne wyszukiwanie czyta `words_current`, `--history` tabelę `words`. Odesłania między jednostkami (`references.sqlite`) i obwieszczenia (`notices.sqlite`) są w opcjonalnej paczce history. Bez niej `refs` zwraca błąd z nazwą brakującej paczki, a `notice` zwraca `available: false`. Wyszukiwanie, odczyt i cytowanie działają.

Pomiar na kandydacie z 16.12 (20 937 aktów, 326 744 jednostki), 17.12.2026:

| | Rozmiar |
|---|---:|
| Paczka acts lite-1 `tar.xz` (transfer) | 191,3 MB |
| Po rozpakowaniu (7 plików) | 1139 MB |
| Lokalny `lookup.sqlite` | ok. 490 MB |
| Instalacja po setup (szczyt = stan końcowy, kompozycje na dowiązaniach) | 1,63 GB |
| Czas `setup --offline` z budową FTS5 (Ryzen 9 9950X, NVMe) | 42 s |
| Budowa paczki `tar.xz` (jeden wątek) | 3 min 14 s |

Składowe transferu (xz -6): units 130 MB, identity 48 MB, relations 11 MB, acts 3 MB, versions 0,7 MB. Pełne `acts.sqlite` źródła miało 1,26 GB, w tym 0,9 GB drugiej kopii tekstu i 0,3 GB FTS. `lite check` porównuje wszystkie wiersze `acts` i `units` (SHA-256 strumienia wierszy), tożsamość każdej bieżącej jednostki i liczbę powtarzających się etykiet.

## Gotowy indeks tekstowy (B03)

Komponent `lookup` to zwykła podpisana paczka z jednym plikiem `lookup.sqlite`, zbudowanym raz
przez `python -m tools.retrieval` na tych samych `acts.sqlite` i `units.sqlite`. Manifest ma
`compat.requires.acts` (SHA-256 obu baz) i `compat.lookup.format` (`lexscope-lookup-1`,
tokenizer `unicode61 remove_diacritics 2`). Budowniczy odmawia, gdy tabela `metadata`
indeksu wskazuje inne bazy. Instalator w stagingu sprawdza związanie, schemat FTS5,
`PRAGMA integrity_check` (od SQLite 3.44 obejmuje FTS5) i to, że „ustawą” i „ustawa”
dają te same wiersze. Zły podpis lub suma: odmowa, nic nie jest aktywowane.

- `setup --text-index local` (domyślnie, tryb oszczędny): bez pobierania, lokalna budowa
  (`local_lookup`). `--text-index prebuilt`: komponent z wydania, gdy jest. Plan ma
  `plan.text_index` (`requested`, `resolved`, `available`). Krok `install_lookup` idzie przed
  aktami, więc złożenie aktów dowiązuje gotowy plik zamiast budować.
- Paczka lookup bez pasujących aktów trafia tylko do magazynu. `pick_lookup` przy każdym
  złożeniu bierze najnowszą zapisaną wersję zgodną z aktami i formatem kodu, a gdy jej nie
  ma, buduje indeks lokalnie. Wydania bez komponentu (beta.1) działają bez zmian.
- Budowa FTS nigdy nie uruchamia modelu ani embeddingów (test).

Pomiary (20 937 aktów, 326 744 jednostki, Ryzen 9 9950X, NVMe):

| | |
|---|---:|
| `lookup.sqlite` | 490 MB |
| Paczka `tar.xz` (transfer) | 268 MB (xz -9: 259 MB, gzip: 301 MB) |
| Lokalna budowa | 25,5 s, 220 MB RAM |
| setup basic z katalogu wydania: lokalnie / gotowy | 45,7 s / 40,2 s |
| Transfer basic: bez / z gotowym indeksem | 189 MB / 457 MB |
| Parytet z lokalnym indeksem (20 zapytań × 2 tryby, top-20) | 40/40 |

**Decyzja (B03):** domyślnie budowa lokalna. Gotowy indeks oszczędza kilka sekund CPU na
szybkim komputerze (na słabym laptopie szacunkowo 30–90 s), ale zwiększa transfer basic
2,4 raza (+268 MB, ok. 43 s przy 50 Mb/s). Komponent zostaje w wydaniu dla wolnych maszyn
z szybkim łączem (`--text-index prebuilt`).

## Indeks semantyczny Qwen w częściach (B04)

Opcjonalne zestawy z własnymi adresami w GitHub Releases. Beta.2 ma jeden: `qwen-small`
(`qwen3-embedding:0.6b`). Kod obsługuje dowolną nazwę `qwen-<wariant>`. Profil podstawowy
nigdy ich nie pobiera. Instaluje je tylko `setup --semantic small` (MODEL.md).

Budowa (autor): `python -m tools.semantic parts BLOKI --release WYDANIE --version V --out
KATALOG` tnie katalog `lexscope-qwen-blocks-1` na surowe części (domyślnie 1 GiB, nigdy
więcej; limit GitHub to 2 GiB na plik) o nazwach `lexscope-qwen-small-<V>-<plik>.NNN`
i zapisuje `qwen-small.parts.json`. `package release-manifest` liczy SHA-256 każdej części
i wpisuje deskryptor do `semantic` podpisanego manifestu wydania:

| Pole zestawu | Znaczenie |
|---|---|
| `set`, `format`, `version`, `created` | `qwen-small`, `lexscope-qwen-blocks-1`, wersja wydania |
| `files[]` | kolejno `index.json`, `keys.i32`, `vectors.f16`: `bytes`, `sha256` złożonego pliku i `parts[]` (`file`, `size` ≤ 1 GiB, `sha256`) w kolejności składania |
| `model` | `name`, `ollama_digest`, `dim`, `quantization`, `gguf_sha256` |
| `requires` | `units.sqlite` (SHA-256), `min_code_version` |
| `totals` | `parts`, `transfer_bytes`, `installed_bytes`, `peak_bytes` |
| `licence_status`, `licence_id`, `licence_notice` | CC BY 4.0, `licenses/semantic.md` |

Instalacja (`tools/semantic.install`), każdy krok przed następnym:

1. Schemat, format, `min_code_version`, związanie z `units.sqlite` zainstalowanych aktów
   (obca baza: odmowa przed pobraniem czegokolwiek).
2. Wolne miejsce szczytowe: pozostałe bajty plus największa część przy pobieraniu.
3. Każda część z GitHub Releases (`release_dist.download_file`: tylko hosty GitHub, HTTP
   Range, limit rozmiaru, SHA-256) albo z lokalnego katalogu wydania. Część z poprawnym
   zakresem w uszkodzonej zainstalowanej kopii tej samej wersji jest kopiowana z niej
   (naprawa pobiera tylko uszkodzone części). Bufor 1 MiB.
4. Doklejenie do pliku w `semantic/<zestaw>/.staging-<klucz>/`, `fsync`, zapis postępu,
   usunięcie pobranej części. Przerwanie: to samo polecenie wznawia od pierwszej
   niedoklejonej części. Zamienione lub uszkodzone części: odmowa (SHA-256).
5. SHA-256 złożonych plików, model w `index.json` wobec manifestu (zły model: odmowa),
   `qwen_blocks.verify` z kluczami wobec pełnego iteratora fragmentów `units.sqlite`.
6. `os.replace` do `semantic/<zestaw>/<wersja>-<sha12>/`, potem atomowy zapis
   `semantic/<zestaw>/ACTIVE`. Poprzednie wersje zostają (czytnik może je mieć
   zmapowane). Windows: rename i zapis wskaźnika są ponawiane przy `PermissionError`.

`setup --verify` sprawdza aktywny zestaw (rozmiary, z sumami także SHA-256 i lista
uszkodzonych części, `verify.semantic`). `setup --repair --package-dir KATALOG_WYDANIA`
albo `setup --repair --release-tag TAG --release-download` (pobiera tylko uszkodzone części,
paczki nadal wymagają katalogu wydania) składa nową kopię obok uszkodzonej. `status` pokazuje `installation.semantic`. Plan ma
komponent `qwen-small` z `sizes.transfer`, `sizes.unpacked`, `sizes.peak_update` i krok
`semantic_qwen-small`. Pobranie wymaga tej samej zgody co paczki (`--release-download`).

## Rozmiary w planie instalacji

`lexscope setup --dry-run --package PACZKA ...` czyta nagłówki i manifest paczki bez
rozpakowania. Dla jej komponentu wpisuje `transfer` (rozmiar pliku), `unpacked`
(`totals.bytes`) i `peak_update` (`shipped_bytes`), ze źródłem w polu `source`. Źródło
komponentu ma wtedy `status: "local_package"`, wersję i status podpisu względem
skonfigurowanych kluczy. Krok planu to `lexscope package install …`. Pozostałe komponenty
nadal mają `bytes: null` z powodem. Rozmiary nie są wpisywane na sztywno.

Pomiar aktywnego wydania z 15 grudnia 2026 (`package build --dry-run`, tylko `stat`, bez
haszowania i kopiowania, wyniki w `data/candidates/night/n06/measure-*.json`). To rozmiary
plików przed archiwizacją. Kompresji nie mierzono.

| Paczka | Pliki | Rozmiar |
|---|---:|---:|
| acts | 6 | 2,45 GB |
| history | 3 | 327 MB |
| vectors (MMLW) | 65 | 364 MB |
| model (runtime) | 2 | 487 MB |
| findings | 1 | 2,2 MB |
| code (pliki śledzone) | 134 | 2,6 MB |

Paczka history nie obejmuje katalogu `notices/` (PDF i teksty obwieszczeń, ok. 1,6 GB). CLI
i MCP czytają obwieszczenia z `notices.sqlite`.

## Ograniczenia

- Nic nie jest opublikowane. Brak klucza produkcyjnego, więc każde wydanie jest testowe
  (`signing: dev`). Pobieranie z GitHub Releases (S10) sprawdzono tylko na lokalnej atrapie
  serwera. Przekierowania GitHuba opisano z wiedzy o jego działaniu, bez prawdziwego
  żądania. Brak sprzątania starych wersji i pobranych katalogów.
- `package verify` nie sprawdza SQLite, bo nic nie zapisuje. SQLite sprawdza `install`
  w stagingu.
- Archiwum skompresowane jest czytane dwa razy: nagłówki, potem treść.
- Klucze nie mają daty ważności ani listy unieważnień. Zmiana klucza oznacza nową wersję
  `tools/package_keys.json`.
- Twarde dowiązania wymagają jednego systemu plików dla `packages/` i `releases/`. Gdzie się nie
  da, `pipeline.link` kopiuje.
