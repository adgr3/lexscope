# Lokalne wyszukiwanie w orzeczeniach

**Dane osobowe.** Orzeczenia mogą zawierać niezanonimizowane dane osobowe. Po pobraniu to
użytkownik je przetwarza i odpowiada za podstawę, zakres i bezpieczeństwo przetwarzania.
LexScope nie anonimizuje pobranych orzeczeń.

## Opcjonalny moduł orzeczeń na komputerze użytkownika (N08, P06)

Orzeczenia są osobną, dobrowolną funkcją uruchamianą przez użytkownika na jego komputerze.
To nie jest część katalogu znalezisk ani żadnej paczki: LexScope nie publikuje orzeczeń,
ich fragmentów, streszczeń, indeksów ani embeddingów, także w paczkach różnicowych, testach
i materiałach pomocniczych. Podstawowa instalacja (akty i znaleziska) działa bez orzeczeń
i offline, nie łączy się z portalami sądowymi i nie ma kroku orzeczeń. Żaden profil nie
wybiera źródła za użytkownika. `setup --profile research --judgments-source X` pokazuje
tylko stan źródła i polecenie planu, niczego nie pobiera (test `test_judgments_optional.py`).

```sh
python lexscope.py sources                                   # rejestr źródeł, warunki, pokrycie
python lexscope.py sources --target "$J" [--duplicates]      # plus stan lokalnych katalogów
python lexscope.py sync judgments --source saos --target "$J" --years 2024-2025 --plan
python lexscope.py sync judgments --source saos --target "$J" --years 2024-2025 \
  --limit 200 --accept-unverified-terms saos                 # powtórz, by wznowić
python lexscope.py sync judgments --source saos --target "$J" --years 2024-2025 \
  --accept-unverified-terms saos --next                      # kolejne okno zmian
python lexscope.py sync judgments --source juddges-pl-nsa --target "$J" \
  --parquet /sciezka/do/pl-nsa.parquet --accept-unverified-terms juddges-pl-nsa
python lexscope.py sync judgments --source juddges-pl-nsa --target "$J" \
  --download --dry-run                                       # EKSPERYMENTALNE (S09), niżej
```

**Źródła eksperymentalne.** Źródło, którego warunki (opracowania albo danych źródłowych)
nie są zweryfikowane, jest eksperymentalne i nie ma automatycznych pobrań. Dziś dotyczy to
wszystkich czterech źródeł. Przebieg wymaga zgody dla tego jednego źródła:
`--accept-unverified-terms ŹRÓDŁO` z tym samym ID co `--source`. Sama flaga bez ID jest
błędem użycia, a zgoda dla innego źródła daje odmowę. Bez zgody `sync judgments` odmawia
(kod 2) zanim utworzy katalog lub otworzy połączenie, także bez terminala i w trybie bez
pytań. Statusu warunków nie zmieniamy bez sprawdzenia źródła.

**Ujawnienie przed pobraniem.** `--plan` (pole `disclosure`) i każde uruchomienie (na
stderr, przed pierwszym żądaniem, także przy odmowie) pokazują: źródło i adres, datę
sprawdzenia warunków osobno dla opracowania i danych, ograniczenia (warunki, limity
uprzejmości, wymóg zgody), zakres lat żądany i dostępny u źródła oraz rozmiar. Wartość
nieznana jest wypisywana jako `unknown`. Przykład dla SAOS bez zgody:

```text
Opcjonalne pobranie orzeczeń · źródło saos: SAOS (sądy powszechne, SN, TK, KIO)
EKSPERYMENTALNE: terms not verified. Brak automatycznych pobrań.
Adres: https://www.saos.org.pl/api/dump/judgments; dokumentacja: https://www.saos.org.pl/help/index.php/dokumentacja-api/api-pobierania-danych. Adresy i dokumentacja przepisane z dokumentacji projektu (odczyt 15.12.2026). W P06 nie sprawdzono ich ponownie online: zadanie bez sieci. [not_rechecked_online, 2026-12-16]
Warunki sprawdzono: opracowanie 2026-12-15, dane źródłowe unknown
Ograniczenia:
  - Warunki (opracowanie, not_verified): …
  - Warunki (dane, not_verified): …
  - Limit uprzejmości: najwyżej 5000 rekordów na przebieg, co najmniej 2.0 s między żądaniami, stop przy HTTP 403 i powtórzonym 429.
  - Źródło eksperymentalne: bez automatycznych pobrań. Uruchomienie wymaga jawnego --accept-unverified-terms saos (także w trybie bez pytań).
  - Dane zostają na tym komputerze. LexScope nie publikuje orzeczeń, fragmentów, streszczeń, indeksów ani embeddingów.
Zakres lat: żądany 2024–2025; u źródła unknown (…)
Rozmiar: rekordy u źródła 546669 (stan 2026-12-15, całe źródło); w wybranych latach unknown; ten przebieg najwyżej 200 rekordów, 4 stron, transfer najwyżej 12000000 B (szacunek: …); dokładny transfer unknown
Stan integracji: Adapter API zrzutu z kursorem, wznowieniem i kanałem usunięć działa na lokalnej atrapie HTTP. Integracji z prawdziwym SAOS w tym module nie sprawdzono (N08).
Zgoda: --accept-unverified-terms saos (NIE podano, przebieg odmówi)
```

**Adresy i dokumentacja.** Rejestr podaje dla każdego źródła adres i odnośnik do
dokumentacji przepisane z wewnętrznych raportów źródłowych (odczyt
15.12.2026) oraz pole `address_check` ze statusem `not_rechecked_online`: w P06 adresów
i dokumentacji nie sprawdzono ponownie online, bo zadanie wykonano bez sieci. Wyjątek: `juddges-pl-nsa` ma
`rechecked_online` (metadane Hugging Face, 17.12.2026, S09).

`$J` to jawny katalog użytkownika. Katalogi `data/audit`, `data/candidates/c04`,
`data/releases`, `data/live` i `data/models` są odrzucane. Każde źródło pisze tylko do
`$J/<źródło>/`: `state.json` (kursor, okno, przyczyna zatrzymania, blokada 403, kursor
usunięć), `manifest.json` (fakty z rejestru w chwili synchronizacji, potwierdzenie warunków,
wejścia z SHA-256, liczniki, ostatni przebieg), `raw/` (strony HTTP w postaci pobranej) oraz
`segment.sqlite` (schemat i zapis z `tools/judgments_update.py`, plus `tombstones`).
Identyfikator orzeczenia to `judgment:<źródło>:<id źródłowy>`.

**Rejestr** `tools/judgment_sources.json` podaje dla źródła adres, wersję, atrybucję,
pokrycie (zakres dat i liczby, gdy znane, inaczej `null` z powodem), dostępność oraz
stan ponownego sprawdzenia adresów (`address_check`).
Warunki są zapisane osobno dla opracowania (`compilation`) i dla danych źródłowych
(`source_data`), bo licencja zbioru nie rozstrzyga praw do danych, z których powstał.
Fakty pochodzą wyłącznie z wewnętrznych raportów źródłowych.

| Źródło | Dostępność | Warunki | Uwagi |
| --- | --- | --- | --- |
| `saos` | `mock_tested` | terms not verified | Brak regulaminu i licencji, robots.txt `Disallow: /api/`, dokumentacja zaprasza do pobierania hurtowego. Domyślnie 2 s między żądaniami, 50 rekordów na stronę, do 5 000 rekordów na przebieg |
| `juddges-pl-nsa` | `local_file` | partly verified | CC BY 4.0 dla opracowania. Prawa do danych CBOSA niezweryfikowane (sprzeciw NSA wobec masowego pobierania). Lokalny Parquet albo eksperymentalne `--download` przypiętej rewizji z Hugging Face (S09) |
| `common-courts` | `unavailable` | terms not verified | Brak API, regulaminu i parsera |
| `kio` | `unavailable` | terms not verified | Brak adaptera |

**Zasady wykonania.** `--plan` niczego nie zmienia, nie tworzy katalogów i nie łączy się
z siecią. Pokazuje górną granicę stron z `--limit`, szacunek rozmiaru (60 KB JSON na rekord
z pilotażu C04) albo `null`, gdy wartość jest nieznana. Zrzut SAOS nie podaje liczby rekordów.
Dla Parquet plan czyta metadane i liczy wiersze w latach. Uruchomienie wymaga jawnego
`--source`, a przy niezweryfikowanych warunkach `--accept-unverified-terms ŹRÓDŁO`.
Potwierdzenie (flaga i czas) trafia do manifestu. `--limit` liczy rekordy przebiegu, a dla HTTP jest zaokrąglany do
pełnych stron. Ponowienie tego samego polecenia wznawia od zapisanego kursora. Zapisane
strony nie są pobierane ponownie. Przerwanie w środku strony cofa jej transakcję, więc
duplikatów nie ma. Inne `--years` przy niedokończonym oknie dają odmowę.

**Grzeczne pobieranie.** Jedno połączenie i stały odstęp, z minimum z rejestru dla
prawdziwego adresu. Odpowiedź uciętą lub niepoprawny JSON ponawiamy i nie zapisujemy.
Poprawny JSON o złym kształcie (nie obiekt, `items` lub `links` nie lista, wpis bez
liczbowego `id`) zatrzymuje przebieg z kodem 3 (`Malformed payload`) i również nie jest
zapisywany, więc to samo polecenie pobiera stronę ponownie. Inne błędy 4xx (np. 404)
zatrzymują bez ponawiania z zachowanym kursorem.
Błędy 5xx i sieci dostają odczekanie 5, 20 i 60 s. 429 z `Retry-After` (sekundy albo data)
czeka do 300 s, 429 bez nagłówka czeka według tego odczekania. Drugie 429 z rzędu albo
dłuższe `Retry-After` kończy przebieg z kodem 3 i zachowanym kursorem. 403 kończy
natychmiast, zapisuje `blocked` i każda kolejna próba jest odrzucana do świadomego
`--clear-block`.

**Duplikaty i usunięcia.** To samo źródło i ID na tej samej lub kolejnej stronie to jeden
rekord. Rewizja jest dopisywana jako `unchanged` albo `updated`. Ta sama sygnatura w dwóch
sądach to dwa rekordy. `sources --target "$J" --duplicates` pokazuje pary o tej samej
sygnaturze między źródłami (etykiety `tools.judgment_identity.classify`) i niczego nie scala.
Kanał usunięć SAOS (`/api/dump/deletedJudgments`) jest czytany po ukończonym oknie. Rekord
lokalny jest wtedy usuwany z `documents`, `texts` i FTS. Zostaje rewizja `deleted` i wpis
w `tombstones`, a raport liczy `tombstoned` i `unknown`. Błąd albo odmowa kanału usunięć
niczego nie usuwa, kończy przebieg kodem 3, a to samo polecenie wznawia kanał od
przerwanej strony. Rekord ponownie opublikowany po usunięciu wraca jako bieżący: znika jego
nagrobek (`revived` w raporcie), a rewizje `inserted`, `deleted`, `inserted` zostają.
Kształt odpowiedzi kanału nie jest opisany w dokumentacji SAOS, więc parser sprawdzono
tylko na atrapie. Nie wiadomo też, czy kanał podaje całą historię usunięć: jeśli tak,
rekord ponownie opublikowany może zostać usunięty w kolejnym oknie. Dla Parquet pełny
przebieg nowej wersji pliku bez `--years` usuwa rekordy, których w niej brak
(`missing_in_snapshot`).

**Offline i zapytania w locie.** Domyślnie nic nie łączy się z siecią: `sources`, `--plan`,
Parquet, krok orzeczeń w `setup` i odmowy. Test `OfflineDefaultTests` blokuje wtedy każde
połączenie i zapytanie DNS poza loopback i wymaga, by nie było ani jednej próby. Zapytania w locie do zdalnego źródła wymagają świadomego włączenia per źródło
(`sources --target "$J" --enable-online saos --accept-unverified-terms saos`, zapis w
`$J/config.json`, wyłączenie `--disable-online`). Żadne źródło w rejestrze nie ma dziś
zweryfikowanego punktu zapytań, więc po włączeniu wynik to nadal odmowa.

Kody wyjścia `sync judgments`: 0 gotowe lub plan, 1 błąd, 2 odmowa (brak zgody dla źródła
eksperymentalnego, blokada 403, źródło niedostępne, inne parametry), 3 zatrzymanie przez
źródło (403, inne 4xx, powtórzone 429, limit ponowień, zły kształt odpowiedzi, błąd kanału
usunięć).

### Działa na atrapach, a co nie jest zintegrowane

- **Działa na atrapach (testy `test_judgment_sources.py` na lokalnym serwerze HTTP
  127.0.0.1 i syntetycznym Parquet, `test_judgments_optional.py`):** paginacja, 429
  z `Retry-After` i bez, powtórzone 429, 403 z blokadą, 404 bez ponawiania, trwałe 5xx
  i ucięta odpowiedź, zły kształt odpowiedzi, przerwanie w środku strony lub partii
  i wznowienie bez duplikatów, duplikaty w obrębie i między stronami, ta sama sygnatura
  w dwóch sądach, raport między źródłami, kanał usunięć (także jego błąd, odmowa, zły
  kształt i wznowienie), rekord ponownie opublikowany po usunięciu, rekord znikający
  z nowej wersji Parquet, `--limit`, `--years`, plan i ujawnienie, zgoda per źródło, brak
  połączeń w trybie domyślnym i w podstawowej instalacji, krok orzeczeń w `setup`.
  Przejście na atrapie nie jest sprawdzeniem produkcyjnym.
- **Odłożone:** test na prawdziwym portalu, w osobnej izolowanej próbie dopiero po
  sprawdzeniu warunków źródła. Ponowne sprawdzenie adresów i dokumentacji online.
- **Niezrobione:** integracja z prawdziwym SAOS (żadne zapytanie nie poszło do saos.org.pl
  z tego modułu), odczyt prawdziwych plików JuDDGES pl-nsa (schemat potwierdzony
  w publicznych metadanych w S09, plików nie pobierano), adaptery `common-courts` i `kio`,
  zapytania w locie do prawdziwego źródła, wykrywanie rekordów znikających z SAOS poza kanałem
  usunięć. Indeks, wektory i wyszukiwanie w katalogu użytkownika opisuje następna sekcja (N09).

## Pobieranie JuDDGES z Hugging Face na życzenie (S09, EKSPERYMENTALNE)

Import lokalny (`--parquet`) działa bez zmian. `--download` pobiera na komputer użytkownika
zbiór `JuDDGES/pl-nsa` w jednej przypiętej rewizji. Cała ścieżka jest eksperymentalna, dopóki
nie przejdzie próby na prawdziwych plikach: testowano ją wyłącznie na syntetycznym Parquet
i lokalnym serwerze HTTP 127.0.0.1. `setup` (także `--profile basic` i `research`) nigdy jej
nie uruchamia i nie proponuje: krok orzeczeń pokazuje tylko polecenie `--plan`.

```sh
python lexscope.py sync judgments --source juddges-pl-nsa --target "$J" --download --dry-run [--json]
python lexscope.py sync judgments --source juddges-pl-nsa --target "$J" --download \
  --accept-unverified-terms juddges-pl-nsa [--non-interactive] [--json] \
  [--limit N] [--years RRRR-RRRR] [--keep-parts] [--index]   # powtórz, by wznowić
python lexscope.py sync judgments --source juddges-pl-nsa --target "$J" --remove
```

**Przed transferem** (stderr, a w `--json` tylko pole `disclosure.download`) widać: repozytorium
i rewizję (sha commita, data zmiany), licencję i jej zakres, warunki (opracowanie i dane
źródłowe osobno), ograniczenia źródła, liczbę części Parquet, łączny rozmiar, ile zostało do
pobrania, miejsce szczytowe (jedna część naraz albo wszystkie przy `--keep-parts`), szacunek
`segment.sqlite` z podstawą, wolne miejsce i ostrzeżenie „ZA MAŁO”. `--dry-run` (albo `--plan`
z `--download`) kończy się tutaj: nie tworzy katalogów i nie otwiera gniazda. Transfer wymaga
`--accept-unverified-terms juddges-pl-nsa`. Na terminalu bez `--non-interactive` trzeba
jeszcze wpisać `tak`. Bez terminala albo z `--non-interactive` wyborem są same flagi.
Za mało miejsca na całość daje odmowę (kod 2) przed pierwszym żądaniem.

**Przebieg strumieniowy.** Części są pobierane po jednej do
`$J/juddges-pl-nsa/download/<rewizja>/data/*.parquet.part`. Przerwany transfer wznawia
nagłówek `Range` (w tym samym przebiegu po 5, 20 i 60 s, potem kolejne uruchomienie tego samego
polecenia). Po pobraniu część musi mieć przypięty rozmiar i SHA-256 (LFS oid z metadanych).
Niezgodna jest usuwana, nie trafia do importu, a przebieg kończy się kodem 3. Zgodna jest
importowana tym samym importerem co `--parquet` (kursor co partię, bez duplikatów) do
`segment.sqlite` i usuwana, chyba że podano `--keep-parts`. Przed każdą częścią sprawdzane jest
wolne miejsce. Brak miejsca w trakcie zapisu (ENOSPC) zostawia `.part` do wznowienia (kod 3).
`--index` po pełnym imporcie aktualizuje oddzielny katalog `$J/_index` (sekcja niżej).
Ponowna instalacja tej samej rewizji nie wysyła żadnego żądania. `--remove` usuwa
`$J/juddges-pl-nsa` (segment, stan, części), odmawia dla katalogu bez śladów modułu, a następne
`judgments index` usuwa te rekordy z indeksu. Żądania idą wyłącznie do `huggingface.co`.
Przekierowania są dopuszczone tylko na https `*.huggingface.co` i `*.hf.co`. Inna rewizja
w `X-Repo-Commit` zatrzymuje przebieg, inne SHA-256 w `X-Linked-Etag` też. Bez ciasteczek,
tokenów i danych użytkownika, z ogólnym User-Agent. Adres zastępczy przyjmuje tylko parametr
funkcji i tylko loopback (testy). W CLI nie ma takiej flagi.

**Sprawdzone metadane (17.12.2026, odczyt publicznych metadanych, bez plików danych i treści).**
Przypięte wartości są w `tools/juddges_hf.json`.

| Punkt końcowy | Wynik |
| --- | --- |
| `huggingface.co/api/datasets/JuDDGES/pl-nsa` | sha `595f2301210eb513c392b437153aa2c5f6683240`, lastModified 2025-04-24T11:36:09Z, 46 plików `data/data_N.parquet`, DOI 10.57967/hf/8776, `cardData` puste (bez pola licencji) |
| `…/api/datasets/JuDDGES/pl-nsa/tree/<rewizja>/data?expand=true` | 46 części, 31 346 748 246 B (52 MB – 764 MB), `lfs.oid` = SHA-256 każdej części |
| `…/resolve/<rewizja>/README.md` (karta) | licencja CC BY 4.0 dla „the actual packaging of these data”, dokumenty do 2025-03-05 (aktualizacja 2025-03-06), pseudonimizacja (art. 4 pkt 5 RODO), jeden podział `train`, tabela pól |
| `datasets-server.huggingface.co/info?dataset=JuDDGES/pl-nsa` | 26 kolumn, w tym wymagane `judgment_id`, `docket_number`, `judgment_type`, `court_name`, `full_text` (string) i `judgment_date` (`timestamp[ms, tz=Europe/Warsaw]`). Konwersja częściowa: 200 000 wierszy, 5 856 952 467 B |
| `HEAD` na adres `resolve` części `data_45.parquet` | 302 na `us.aws.cdn.hf.co`, `X-Repo-Commit` = rewizja, `X-Linked-Etag` = SHA-256 z drzewa, `Accept-Ranges: bytes` |

Rozbieżność: karta opisuje `full_text` jako sentencję, a schemat ma osobno `sentence`,
`reasons_for_judgment` i `full_text`. Moduł indeksuje `full_text` jak dotąd. Czy zawiera
uzasadnienie, nie sprawdzono, bo wymagałoby to odczytu treści. Kolumn nie brano
z wariantu enriched. Test syntetyczny używa tych samych nazw i typów, także daty ze strefą
(data lokalna Warszawy).

**JuDDGES/pl-court-raw** (rewizja `b0f2bb881fb649434ac15208bc633786fa342d09`, 9 części,
9 217 840 711 B, 437 450 rekordów, karta: CC BY 4.0 dla opracowania, źródło
orzeczenia.ms.gov.pl) ma wszystkie sześć wymaganych kolumn (`cardData.dataset_info`
i datasets-server, `judgment_date` bez strefy). Zgodność schematu jest potwierdzona, ale zbiór
nie jest włączony. Rekordy sądów powszechnych potrzebują osobnego ID źródła w rejestrze
i katalogu instalatora (`tools/setup_catalogue.json`, `tools/setup_plan.py`, poza zakresem S09).
Warunki portalu MS są niezweryfikowane.

**Ograniczenia.** Nie pobrano ani jednej prawdziwej części, więc czas importu, rozmiar
`segment.sqlite` (szacunek 3,0 × rozmiar części, czyli ok. 94 GB dla całości) i zachowanie CDN
przy wznowieniu są niezmierzone. Liczba rekordów nie wynika z metadanych. Obsługiwana jest
tylko przypięta rewizja, a nowa wymaga aktualizacji `tools/juddges_hf.json` po ponownym
sprawdzeniu metadanych. `judgment_id` pl-nsa ma postać `/doc/…`, więc identyfikator to
`judgment:juddges-pl-nsa:/doc/…`. Sprawdzenie SHA-256 części pozostawionej przez `--keep-parts`
wymaga ponownego odczytu całego pliku. Testy: `test_juddges_hf.py` (20).

## Indeks, wektory i wyszukiwanie w katalogu użytkownika (N09)

Przebieg: `sync judgments` (wyżej) → `judgments index` → opcjonalnie `judgments embed` →
`judgments search` / `get` / `cited-by`. Wszystko działa lokalnie i offline.

```sh
python lexscope.py judgments index --target "$J" --estimate --sample 50 [--release R]
python lexscope.py judgments index --target "$J" [--release R]     # alias: index judgments
python lexscope.py judgments embed --target "$J" --model data/models/mmlw --estimate
python lexscope.py judgments embed --target "$J" --model data/models/mmlw  # alias: embed judgments
python lexscope.py judgments search --target "$J" "FIKC I C 7/24"
python lexscope.py judgments search --target "$J" "najem lokalu" --kind wyrok --from 2024
python lexscope.py judgments search --target "$J" --semantic --model data/models/mmlw "zapytanie"
python lexscope.py judgments get --target "$J" judgment:juddges-pl-nsa:<id>
python lexscope.py judgments cited-by --target "$J" DU/1974/141:art-52
python lexscope.py judgments status --target "$J"
python lexscope.py --release R mcp --judgments-root "$J"     # także: web --judgments-root "$J"
```

**Nazwy poleceń.** Główne `index` buduje i zastępuje bazę próbki prawa, więc nie dostało
podpolecenia. Orzeczenia mają własną grupę `judgments`. `index judgments` i `embed judgments`
są aliasami przepisywanymi na `judgments index` i `judgments embed`. Alias działa tylko wtedy,
gdy `index` albo `embed` jest słowem polecenia (plik migawki o nazwie `judgments` trzeba
podać ze ścieżką, np. `./judgments`). `--target` przechodzi tę samą kontrolę co w `sync
judgments`: katalogi współdzielone są odrzucane bez odczytu.

**Układ na dysku.** Moduł pisze wyłącznie do `$J/_index/`. Paczka i wydanie aktów pozostają
bez zmian. Test porównuje sumy wszystkich plików wydania przed i po budowie z `--release`.

| Ścieżka | Zawartość |
| --- | --- |
| `manifest.json` | schemat `lexscope-user-judgments-index-1`, `complete`, wejścia (SHA-256 każdego `segment.sqlite`, liczby rekordów, bajty tekstu, nagrobki), liczniki ostatniego przebiegu, wydanie powiązań |
| `meta.sqlite` | tabele `docs`, `sigs`, `shards` i `info` jak w indeksie C05, więc wyszukiwanie korzysta z tej samej klasy `tools.judgments_index.Index` (BM25 z globalnym IDF, filtry, sygnatury). Dodatkowo `entries` (stały numer, suma kontrolna rekordu, SHA-256 tekstu, sekcje) i `removals` (dziennik usunięć z przyczyną) |
| `fts/<źródło>.sqlite` | jedna część FTS5 na źródło, `detail=full`, `contentless_delete=1` (pojedynczy rekord można zastąpić lub usunąć; wymaga SQLite ≥ 3.43) |
| `links.sqlite` | powiązania orzeczenie → przepis w schemacie `tools/judgment_links.py` dla wydania z `--release` |
| `vectors/<przestrzeń>/` | `journal.bin` (wektory adresowane treścią, `tools.vecstore.Journal`), `chunks.sqlite` (dokument → klucze fragmentów z sekcją) i `manifest.json` (tożsamość modelu jak w VECTORS.md, liczby) |

Usunięcie katalogu `$J` (albo samego `$J/_index`) odłącza moduł. Akty, znaleziska i MCP
działają dalej. Z `--judgments-root` wskazującym brakujący katalog narzędzia MCP
`search_judgments`, `get_judgment` i `provision_judgments` zwracają błąd `unavailable`
z instrukcją instalacji. Odpowiedzi WWW zawierają wtedy `module_not_installed`, a CLI
kończy się kodem 2 z polem `installed: false`. `judgments status` zwraca kod 0 z tą samą
instrukcją. `--judgments-root` wyklucza się z `--judgments` (wspólny katalog C04/C05).

**Identyfikatory i rodzaje.** Każdy wynik ma `judgment_id` = `judgment:<źródło>:<id
źródłowy>`. Numer `id` w indeksie jest stały dla rekordu (AUTOINCREMENT, nie wraca po
usunięciu), ale obowiązuje tylko w tym katalogu. Rodzaj dokumentu (`kind_norm`: wyrok,
postanowienie, uzasadnienie, uchwała…) pochodzi z pola źródła. Brak albo nieznana wartość
daje `unknown`. Sekcje: tylko osobny wiersz z nagłówkiem `UZASADNIENIE` (także rozstrzelonym)
dzieli tekst na `sentencja` i `uzasadnienie` (`section_rule: heading`). Dokument zapisany jako
uzasadnienie ma jedną sekcję `uzasadnienie` (`document_kind`). W pozostałych przypadkach
cały tekst jest jedną sekcją `unknown` (`none`). Nic nie jest zgadywane. Ta sama sygnatura
w różnych sądach albo źródłach daje osobne wyniki. Nic nie jest zwijane ani scalane.

**Przyrostowość, wznowienie, usunięcia.** Rekord z tą samą sumą kontrolną jest pomijany
(`unchanged`). Zmieniony rekord zachowuje numer, a jego wiersze FTS, metadane, sygnatury
i powiązania są zastępowane. Rekord z nagrobkiem N08 (`removed_tombstone`), brakujący
w segmencie (`removed_missing`) albo z usuniętego katalogu źródła znika z FTS, `docs`,
`sigs` i `links.sqlite`. Wpis trafia do `removals`. Partie po 200 rekordów są jedną
transakcją na dołączonych plikach. Przerwanie traci najwyżej bieżącą partię. W tym czasie
`manifest.json` ma `complete: false`, a wyszukiwanie odmawia z poleceniem wznowienia. To samo
polecenie kończy pracę. Bez `--release` budowa używa wydania zapisanego w manifeście. Gdy
go brak, powiązania zmienionych rekordów są usuwane i liczone jako `links_stale`. Inne wydanie
(inna suma `units_sha256`) przebudowuje wszystkie powiązania.

`judgments embed` liczy wektory sekcji (prefiks: sygnatura, sąd, rodzaj i nazwa sekcji).
Kluczem fragmentu jest SHA-256 przestrzeni modelu i dokładnej sekwencji tokenów, jak
w VECTORS.md. Dokument z niezmienionym tekstem i nagłówkiem jest pomijany. Z dokumentu
zmienionego liczone są tylko nowe klucze. Fragmenty usuniętych dokumentów znikają
z `chunks.sqlite`, a wektory nieużywane przez żaden dokument są wycinane z dziennika przez
atomowe przepisanie `journal.bin` (`vectors_removed`). Przerwane liczenie zostawia gotowe
partie w dzienniku i wznowienie ich nie liczy ponownie. Model działa na CPU przez ONNX
(`encoder.onnx`, po jednej sekwencji), bez GPU, sieci i płatnych usług. Wyszukiwanie
`--semantic` zwraca dokument według najlepszego fragmentu z nazwą jego sekcji. Wektory starsze
od indeksu dają notę z poleceniem `judgments embed`.

**Hybrydowo (N10).** `judgments search --mode hybrid --model M` (MCP `search_judgments`
z `mode: hybrid`, WWW `#judgments?q=…&mode=hybrid` przy `web --judgments-root J --model M`)
łączy 100 pierwszych trafień BM25 i 100 wektorowych tym samym łączeniem RRF co wyszukiwanie
przepisów (`tools.retrieval.fuse`, wagi i `RRF_K` z `Finder`). Wynik ma `fused_score`
i `ranks` (miejsce w każdym rankingu albo null). Bez modelu, bez wektorów, z filtrami,
sortowaniem po dacie, pustym zapytaniem albo sygnaturą wynik jest zwykłym BM25 z polem
`fallback`, które podaje przyczynę. Jakości rankingu hybrydowego orzeczeń nie mierzono
(brak zestawu pytań do orzeczeń, dane tylko fikcyjne).

**Przepisy i wersje.** Z `--release` każdy tekst przechodzi przez tę samą ekstrakcję co
w C05 (`judgment_links.links_of`, `insert_judgment`). `get` zwraca `provisions` z polami
status, `confidence`, `grade`, flagi (`target_version_differs`, `target_original_amended`,
`target_amended_after_judgment`, `cited_consolidated_text`, `judgment_date_unknown`…)
i `version` (data orzeczenia, adres Dz.U. powołany w tekście, rodzaj lokalnego tekstu).
Dołączona jest nota, że lokalne brzmienie nie musi być tym, które stosował sąd. Wadliwa data
orzeczenia (np. wcześniejsza niż rok z sygnatury) nie jest używana i daje flagę
`judgment_date_unknown`. `cited-by` (MCP `provision_judgments`) szuka w przeciwnym kierunku.

**Szacunek przed dużą operacją.** `--estimate` buduje w tymczasowym katalogu wewnątrz `$J`
(ten sam dysk, z kosztem fsync) pusty indeks i indeks próbki `--sample` rekordów (po kolei
ze wszystkich źródeł). Mierzy sekundy i bajty, a potem ekstrapoluje: koszt pustego indeksu +
(próbka − pusty) × bajty tekstu całości / bajty tekstu próbki. Pole `method` podaje wzór,
a `basis` liczby pomiaru. Katalog tymczasowy jest usuwany, a `$J/_index` pozostaje bez zmian.
Bez `--model` czas i miejsce wektorów mają wartość `null` i wpis w `unknown`. Gdy próbka nie
trwa dłużej niż pusty indeks, szacunek czasu obejmuje tylko koszt stały i ma wpis w `unknown`.
`disk` porównuje wynik z wolnym miejscem.

**Pomiar wyłącznie na danych fikcyjnych** (200 wygenerowanych rekordów, 365 KB tekstu,
jeden plik Parquet, mini-wydanie testowe, przebieg 15.12.2026 na komputerze deweloperskim;
`data/candidates/night/n09/transcript.txt` poza Git). Indeks z powiązaniami trwał 0,70 s
i zajął 574 KB (156 powiązań `resolved`). Szacunek z 20 rekordów: 1,6 s i 487 KB.
Wektory MMLW na CPU: 455 fragmentów w 9,1 s i 357 KB dziennika. Szacunek z 10 rekordów:
17,5 s i 452 fragmenty. Aktualizacja jednego rekordu: 1 wiersz FTS zapisany i 1 usunięty,
1 powiązanie, 1 nowy wektor, 3 użyte ponownie i 1 wycięty. Usunięcie: 1 wiersz FTS,
1 powiązanie, 2 fragmenty i 2 wektory. Te liczby nie mówią nic o czasie, rozmiarze ani
jakości na prawdziwym korpusie.

**Działa (testy `test_user_judgments.py` na danych fikcyjnych):** dwie identyczne sygnatury
różnych sądów i źródeł (Parquet i atrapa SAOS), rodzaje i sekcje, aktualizacja jednego
dokumentu (liczniki i niezmienione powiązania pozostałych), wznowienie po przerwaniu indeksu
i liczenia wektorów, usunięcie z FTS, metadanych, powiązań i wektorów, pewność i zastrzeżenia
wersji, szacunek z podstawą, MCP, WWW i CLI po odłączeniu i po usunięciu modułu, aliasy
poleceń. Opcjonalny test z lokalnym modelem (7 fragmentów, CPU) jest pomijany bez
`data/models/mmlw`.

**Ścieżka przepis → orzeczenia (N10).** `explore ID` (MCP `explore_unit`, WWW panel
„Przepis w kontekście” pod tekstem przepisu) pokazuje do 10 orzeczeń z modułu, które
powołują przepis, z tym samym `judgment_id` co `cited-by`. Bez modułu pokazuje polecenia
instalacji. WWW `#judgments` przy `--judgments-root` wyszukuje w module użytkownika
(filtry źródła, rodzaju, sądu i dat). Bez modułu ekran pokazuje te same polecenia.

**Niezrobione albo ograniczone:** filtr wzorców danych osobowych przed
embeddingiem (sekcja C05 niżej), ANN i mmap. Wyszukiwanie wektorowe ładuje cały dziennik do
pamięci, co wystarcza dla małych zbiorów. Nie ma wykrywania sekcji bez nagłówka ani
podziału wyroku z kilkoma uzasadnieniami. Nie ma też wyszukiwania naraz w indeksie
użytkownika i wspólnym C05. Nie mierzono działania na prawdziwych danych.
