# Synchronizacja

Pod tą nazwą działają dwie różne rzeczy. Nie myl ich.

| | Synchronizacja u użytkownika | Budowa wydania (deweloperska) |
|---|---|---|
| Polecenie | `sync --target D` z `--status`, `--check`, `--dry-run`, `--yes`, `--rollback` | `sync --out DIR`, `release build` |
| Dla kogo | każda instalacja (agents/install.md, krok O) | opiekun projektu |
| Co robi | dokłada zmiany z ELI jako warstwę w `D/sync`; podpisane wydanie zostaje bez zmian | buduje nowe wydanie od 109 list rocznych |
| Sieć | tylko eli.gov.pl: kanał zmian i pliki zmienionych aktów | tysiące zapytań do ELI, opcjonalnie dziennikustaw.gov.pl |
| Wymaga | samej instalacji (tekst z PDF przez pypdfium2) | Poppler, tokenizer, opcjonalnie OCR, GPU do wektorów |
| Czas | zwykle około minuty | godziny |

## Synchronizacja u użytkownika (beta.3)

`P`, `C` i `D` jak w [INSTALL.md](INSTALL.md): prywatny Python, folder programu, dane instalacji.

```sh
"$P" "$C/lexscope.py" sync --status --target "$D" --json     # daty i stan warstwy, bez sieci
"$P" "$C/lexscope.py" sync --check --target "$D" --json      # zmiany w ELI od ostatniej synchronizacji, baza bez zmian
"$P" "$C/lexscope.py" sync --dry-run --target "$D" --json    # plan: dokumenty, szacowany transfer i czas
"$P" "$C/lexscope.py" sync --target "$D" --yes --json        # synchronizacja (bez --yes: podgląd)
"$P" "$C/lexscope.py" sync --rollback --target "$D" --json   # poprzednia warstwa
```

- **Źródło.** Kanał zmian ELI `GET https://eli.gov.pl/api/changes/acts?since=` od kursora (największy przetworzony changeDate, z marginesem jednego dnia; eli.gov.pl pamięta odpowiedź kanału dla tego samego adresu przez wiele godzin, więc zapytanie zaczyna się dodatkowo do doby wcześniej o przesunięcie zmienne co sekundę, a starsze rekordy odrzuca program), potem PDF-y nowych aktów i nowych tekstów ujednoliconych. Odstęp między zapytaniami 0,35 s, ponowienia przy 429/5xx, `--max-requests` ogranicza przebieg. Rekord z changeDate w przyszłości (21.12.2026 kanał podał DU/2016/64 z datą 2027-12-18) jest przetwarzany, ale kursor nie idzie dalej niż na jutro (UTC), bo inaczej kolejne sprawdzenia przez rok nie widziałyby zmian. TLS: magazyn certyfikatów systemu plus paczka certifi (Windows dodaje root, np. Certum EC-384 dla eli.gov.pl, dopiero gdy potrzebuje go CryptoAPI, a Python tego nie wywołuje). Treść pytań użytkownika nigdy nie trafia do ELI.
- **Warstwa.** `D/sync/gen-NNNN/` (akty, jednostki, indeks FTS5, raport), `D/sync/ACTIVE` wskazuje aktywną, `D/sync/state.json` trzyma kursor, daty `last_check` i `last_success`, kolejkę ponowień. Nowa warstwa powstaje w katalogu tymczasowym z kopii poprzedniej i jest włączana atomowo dopiero po sprawdzeniu. Trzy ostatnie zostają do `--rollback`. Pliki `D/releases/` i `D/packages/` nie są zmieniane.
- **Wznowienie.** Pobrane pliki leżą w `D/sync/cache/`, więc przerwanie (kod 6) i ponowienie nie pobierają ich drugi raz. Przebieg bez nowych rekordów w ELI nic nie pobiera i nie tworzy warstwy.
- **Granice.** Ustawa zmieniająca dostaje własny tekst, a akt zmieniany zostaje w brzmieniu sprzed zmiany (`amended_local_acts`), dopóki ELI nie udostępni tekstu ujednoliconego. Akty bez pliku w ELI (`awaiting_text`) i dokumenty bez warstwy tekstowej (`needs_ocr`, kolejka ponowień) mają tylko metadane. Data changeDate przesuwa się także przy samych metadanych. Wynik nie potwierdza obowiązywania przepisu.
- **Wektory (U09).** Przy wyszukiwaniu semantycznym small i lokalnej Ollamie z tym samym modelem i digestem `sync --yes` liczy wektory tylko jednostek warstwy do `gen-NNNN/qwen-small.sqlite` (te same porcje, prefiks i normalizacja co indeks bazowy). Jednostki o tym samym tekście biorą wektory z poprzedniej warstwy albo z indeksu bazowego. Limit jednego przebiegu to 4 min (`--vectors-minutes N`, 0 pomija); stan `partial` dokończy kolejne `sync --yes`, które przyniesie nowe zmiany, albo `sync --yes --vectors-minutes 60`. Przebieg bez zmian w ELI nie liczy wektorów, tylko podaje ich stan, więc kończy się w kilka sekund (U11). Bez Ollamy stan `skipped` z powodem, synchronizacja udana. Wektory bazowe przesłoniętych aktów nigdy nie wracają w wynikach, `--rollback` przełącza wektory razem z warstwą. Pomiar: 6981 jednostek, RTX 5090 87–109 s, VM z Windows 11 na samym CPU ok. 47 jednostek/min, czyli ok. 2,5 h na całość (U11).
- **Ranking.** Trafienia bazy i warstwy tworzą jedną listę BM25 ze statystykami słów liczonymi dla całości (`overlay_bm25`), nowe akty liczą się jak tekst aktualny, dopasowanie tytułu daje premię. Ocena na 43 pytaniach o nowe akty: MRR hybrydy z 0,035 do 0,753, kontrolne pytania bazowe bez pogorszenia (data/candidates/beta3/u09).
- **Kody.** 0 ok, 2 błędna opcja, 3 brak instalacji albo trwa inna synchronizacja, 4 częściowo (warstwa aktywna, część dokumentów czeka), 5 nowa warstwa nie przeszła kontroli (poprzednia działa), 6 przerwano, 8 eli.gov.pl niedostępne (nic nie zmieniono).
- **MCP.** `get_sync_status` i `check_law_changes` tylko czytają ([MCP.md](MCP.md#aktualizacja-i-synchronizacja-beta3)). Synchronizację wykonuje agent z terminalem przez CLI.

Próba na kopii instalacji beta.2 (21.12.2026): `sync --check` 0,8 s i 1,7 MB, pierwsza synchronizacja 66 s, 124 zapytania, 101,5 MB, warstwa 29 MB; kolejna 10–13 s i 23,6 MB; przebieg bez zmian 0,3 s i 35 kB.

## Budowa wydania (deweloperska)

Ustaw OLD na katalog poprzedniego wydania, a NEW na nowy katalog wewnątrz data/. Każde wydanie ma własny zestaw roczników. Ponowienie z tym samym NEW wznawia pracę z zapisaną listą. Aby pobrać świeże roczniki, wybierz nowy NEW. Traktuj katalogi cache jako niezmienne, gdyż niezmienione pliki mogą mieć wspólne dowiązania twarde.

Na pierwszym uruchomieniu bez istniejących danych pomiń --seed i --reuse. To oznacza wiele tysięcy zapytań do ELI. Wymagane są Poppler i tokenizer Qwen3-Embedding-8B. Parametr --lists pozwala użyć już pobranych roczników ELI, np. data/live/DU.

```sh
uv sync --extra audit --locked
uv run --extra audit lexscope.py sync --out "$NEW" --seed "$OLD" --reuse "$OLD" --index --alternate
uv run --extra audit lexscope.py coverage "$NEW"
uv run --extra audit lexscope.py --db "$NEW/acts.sqlite" search "stypendiów sportowych"
```

W trybie przyrostowym sync porównuje changeDate między listami, pobiera nowe szczegóły i ponownie pobiera ujednolicone PDF-y zmienionych pozycji. Zakłada niezmienność ogłoszonych PDF-ów i zgodność dat ELI. Brak zmiany daty nie gwarantuje identyczności z plikiem na serwerze. W razie błędu pobieranie kończy się bez podmiany bazy. --alternate pozwala zastąpić nieczytelny tekst pierwotny źródłem z dziennikustaw.gov.pl. Surowe PDF-y pozostają w cache. --reuse korzysta z istniejących tekstów po kontroli SHA-256. Używaj tego samego tokenizera przy ponownym wykorzystaniu liczników. Indeks SQLite jest budowany od nowa i zastępowany po przejściu kontroli integralności.

### OCR pustych dokumentów

Opcjonalny etap korzysta z PyMuPDF i danych językowych Tesseract. W tej wersji działa na całych pustych dokumentach. Nie uzupełnia pojedynczych pustych stron w środku dokumentów. Wyniki pozostają oznaczone jako niezweryfikowane.

```sh
mkdir -p data/tessdata
curl -fsSL https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/pol.traineddata -o data/tessdata/pol.traineddata
echo 'c4476cdbc0e33d898d32345122b7be1cbf85ace15f920f06c7714756e1ef79b2  data/tessdata/pol.traineddata' | sha256sum -c -
uv run --with pymupdf --extra audit python tools/ocr_pages.py "$NEW/cache/pdf" "$NEW/texts/manifest.jsonl" data/tessdata data/ocr
uv run --extra audit lexscope.py sync --out "$NEW" --seed "$OLD" --index --alternate --ocr data/ocr
```

### Powtarzalne wydanie jednym poleceniem (B06)

`tools/pipeline.py` łączy wszystkie kroki. Ręczne polecenia powyżej i w innych plikach *.md nadal działają.

```sh
P=.venv/bin/python; OLD=data/releases/2026-12-15; NEW=data/releases/NOWE
$P lexscope.py release build --out "$NEW" --previous "$OLD" [--with-vectors] [--offline] [--promote]
$P lexscope.py release status "$NEW"          # stan kroków, czasy, błąd
$P lexscope.py release verify "$NEW"          # same testy, tylko odczyt, dowolne wydanie
$P lexscope.py release diff "$OLD" "$NEW"     # skrót różnic; --json pełny raport
$P lexscope.py release promote "$NEW"         # tylko po udanym verify
$P lexscope.py release rollback               # powrót do poprzedniego aktywnego
$P lexscope.py release active
```

Kroki w kolejności zależności: refresh (listy, szczegóły i PDF z ELI, acts.jsonl, sync.json) → prepare (teksty, tokeny) → snapshot (acts.sqlite) → units → relations → notices (wybór i PDF obwieszczeń) → notice_index → versions → identity (z `--previous` przenosi ID) → references → lookup → vectors (tylko z `--with-vectors`) → verify → diff. `--steps a,b` uruchamia tylko wskazane kroki, `--force a,b` wymusza ich ponowienie.

**Stan i wznowienie.** `NEW/pipeline/state.json` zapisuje dla każdego kroku status, odcisk wejść (treść plików, listy katalogów z rozmiarem i czasem, parametry, kod narzędzia), odciski wyjść, wynik i czas. Krok jest pomijany, gdy oba odciski się zgadzają. Drugie uruchomienie bez zmian niczego nie zapisuje poza stanem. Po błędzie lub przerwaniu (także `kill -9`) to samo polecenie wznawia pracę od nieukończonego kroku. Refresh i notices nie pobierają ponownie plików już zapisanych. Narzędzia zapisują wyniki do pliku tymczasowego i podmieniają je przez rename. `pipeline/hashes.json` to pamięć podręczna sum SHA-256.

**Osobne katalogi.** Budowa odmawia zapisu do aktywnego wydania, do `--previous`, do `--seed` i do istniejącego katalogu bez `pipeline/`. Niezmienione PDF-y, szczegóły ELI, teksty, PDF-y obwieszczeń i ich teksty są dowiązane twardo z poprzedniego wydania. Wyniki, które nie zależą od wydania (acts.sqlite, units, relations, notices.sqlite, versions, lookup), są dowiązywane, gdy poprzednie wydanie zapisało ten sam odcisk kroku. lookup.sqlite i wektory są dowiązywane, gdy poprzednie wydanie ma je dla bajtowo tych samych units.sqlite i acts.sqlite. Żaden plik nie jest otwierany do zapisu w miejscu. Nowy plik powstaje obok i zastępuje dowiązanie.

**Podział.** Kod buduje `units-v2`, a 2026-12-15 ma `units-v1`. `--segmenter previous` zachowuje poprzedni units.sqlite, gdy wejścia podziału są identyczne, a przy zmienionych tekstach kończy się błędem. Domyślne `current` buduje v2, co wymaga nowych wektorów (ok. 33 tys. fragmentów, VECTORS.md).

**Wektory.** Brakujące wektory liczy tylko GPU w data/embed-env. Gdy wszystkie klucze są znane, krok działa w .venv na CPU. W przeciwnym razie kończy się poleceniem do uruchomienia albo, z `--embed-python data/embed-env/bin/python`, uruchamia je sam z `HF_HUB_OFFLINE=1`.

**Blokady.** `NEW/pipeline/lock` (flock) wyklucza drugą budowę tego samego katalogu i od razu podaje pid, czas i polecenie posiadacza. Plik po zmarłym procesie jest przejmowany, bo jądro zwalnia flock. Promocję i rollback chroni `data/releases/.ACTIVE.lock`. Czytelnicy (CLI, web, MCP) nie biorą blokad. Czytają niezmienne katalogi.

**Aktywne wydanie.** `data/releases/ACTIVE` zawiera ścieżkę wydania względem swojego katalogu. Zmiana to zapis pliku tymczasowego, fsync i jeden atomowy rename. Każda zmiana trafia do `ACTIVE.log`. Inny plik wskazuje `--marker` albo `LEXSCOPE_ACTIVE`. Polecenia units, find, unit, links, version, refs i web bez `--release` biorą wydanie z tego pliku. `--release` działa jak dotąd. search i get bez `--db` dalej używają próbki. Promocja wymaga stanu `verified` i niezmienionych od weryfikacji wyjść. Wydanie bez stanu, np. 2026-12-15, przechodzi przed promocją pełną weryfikację tylko do odczytu. Nieudana budowa zostaje na dysku ze stanem `failed` lub `running` i nie staje się aktywna.

**Weryfikacja** (`NEW/pipeline/verify.json`) obejmuje: PRAGMA quick_check każdej bazy, zgodność liczby aktów (acts.jsonl, manifest, acts.sqlite, relations), aktów z jednostkami i spadek co najwyżej 5% względem poprzedniego wydania. Sprawdza też strażników startu: lookup↔units/acts, identity↔units, references↔units, versions↔as_of, notices↔wybór w relations. Liczy SHA-256 każdego tekstu i sklejenia jednostek (UNITS.md) oraz SHA plików wektorów i ich zgodność z units/acts. Dochodzą odczyty przez Explorer: lista jednostek, unit po unit_id, adres „DU/r/p art N”, wyszukiwanie słów, powiązania, wersja i odesłania.

**Różnice** (`NEW/pipeline/diff.json` i `diff.txt`) obejmują: akty dodane, usunięte i o zmienionym SHA tekstu, jednostki według identity.sqlite (rewizja bez zmian, rodzaje dopasowania, wycofane), powiązania ELI według typu, wybór i PDF obwieszczeń, przejścia kategorii wersji, odesłania według statusu, wektory użyte ponownie i policzone, czasy kroków oraz tabele, których treść się różni.

**Sieć i koszty.** Żaden krok nie korzysta z usług płatnych ani zewnętrznych modeli. SubQ (tools/eval_control_build.py) nie należy do budowy. Strażnik gniazd w procesie budowy dopuszcza tylko eli.gov.pl, a z `--alternate` także dziennikustaw.gov.pl. `--offline` blokuje każde połączenie i bierze listy i pliki z `--previous` lub `--seed`. Sieć wykorzystują tylko refresh (nowe wydanie oznacza 109 list rocznych i pliki zmienionych pozycji, ok. 0,6 s na zapytanie z ponowieniem przy 429/5xx) i notices. Czas kosztują snapshot (ok. 30 s), references (ok. 65 s) i, przy zmianie podziału, wektory na GPU.

**Próba 15 grudnia 2026** (`--offline --segmenter previous --with-vectors`, kandydat data/candidates/b06/rehearsal-2026-12-15, bez sieci): 2 min 36 s, szczyt RAM 1,5 GB. Czasy kroków: refresh 6 s, prepare 13 s, snapshot 28 s, identity 17 s, references 65 s, verify 7 s, diff 9 s, pozostałe poniżej 2 s. Nowe dane zajmują 1,9 GB. Dowiązano 47 tys. plików (11 GB cache, 1,6 GB obwieszczeń, units, lookup, wektory). Brak różnic w treści. Bajtowo równe są acts.sqlite (zbudowany od nowa), units, relations, notices, versions i lookup. Różnią się tylko historia w identity.sqlite (drugie wydanie w releases i release_revisions, last_release w acts, meta) oraz meta references.sqlite (nazwa wydania, czas parsowania). Ponowne uruchomienie pominęło wszystkie kroki w 5,7 s i nie zmieniło żadnego pliku. Ścieżka sieciowa była testowana tylko z fałszywym serwerem (test_pipeline.py).

### Wydanie z 15 grudnia 2026

Porównanie 109 roczników dało 25 nowych pozycji, 10 poza filtrem i 116 zmian znacznika metadanych. Pierwsze uruchomienie pobrało 83 PDF-y, w tym 24 brakujące i 59 ponownie pobranych tekstów ujednoliconych. Ponowienie wykorzystało wszystkie 14 618 lokalnych plików. Dla trzech uszkodzonych dokumentów z 2008 r. wykorzystano dodatkowe kopie z Dziennika Ustaw. Wydanie zawiera 193 972 przeszukiwalne strony. Pełny raport tworzy polecenie coverage z opcjonalnym --judgments data/audit/judgments.

### Historia i aktualizacja przyrostowa (N02)

Domyślny zakres się nie zmienia: wydanie bez `--history` zawiera tylko statusy „obowiązujący” i „akt posiada tekst jednolity”, a jego pliki są bajtowo takie jak przed N02. `--history statutes|regulations|all` dobiera pozostałe akty danego typu (uchylone, bez statusu, objęte tekstem jednolitym itd.) z polem `scope: "history"` w acts.jsonl i acts.sqlite. Wyszukiwanie (`find`, `search`, MCP `find_units`, Explorer) domyślnie je pomija. Obejmuje je dopiero `find --history`, MCP `include_history=true` albo `Explorer.find(..., history=True)`. Jawny adres „DU/r/p art N” trafia do każdego aktu. WWW nie ma jeszcze przełącznika. `coverage`, `release status` i `sync.json` liczą osobno `current` i `history`, z rodzajem tekstu w każdym zakresie.

Kolejność pracy:

1. Plan braków (`python -m tools.history`, tylko odczyt) dzieli brakujące akty historyczne na `reuse_verified`, `needs_verification`, `fetch_eli` i `no_source`. Podaje też szacunek zapytań, bajtów, czasu i dysku. Nieznane wartości oznacza wprost jako `unknown`.
2. Kopie lokalne `reuse_verified` są używane przez `--local-plan PLAN/plan.jsonl`. Weryfikacja obejmuje nazwę pliku zgodną z ELI, nagłówek i koniec PDF, bajty niewspółdzielone z innym ELI, warstwę tekstową, „poz. N” i co najmniej połowę słów tytułu na pierwszych stronach. Plik jest kopiowany (nie dowiązywany), a przed użyciem sprawdzane są ponownie rozmiar i SHA-256. Pochodzenie trafia do `cache/provenance/DU/r/p.json` i pola `provenance` w acts.jsonl, a przy kolejnych wydaniach jest dowiązywane razem z PDF. Obce JSONL i Markdown pozostają kandydatami i nie są używane jako tekst.
3. Brakujący materiał pobiera istniejąca synchronizacja. Każde zapytanie przechodzi przez `tools.sync.counted`. `--max-requests N` ustala budżet przebiegu, `--stop-on-refusal` kończy pracę na pierwszym 429/403 bez ponowień, a `--request-interval S` wydłuża odstęp (domyślnie 0,58 s). Retry-After jest respektowane do 120 s. Dłuższe oznacza błąd. Przerwany przebieg ma w stanie `last_run.resume` z dokładnym poleceniem wznowienia. Zapisane pliki nie są pobierane ponownie.

Bez sieci (`--offline --lists DIR`) akt historyczny bez szczegółów ELI w źródle może powstać tylko z kopii lokalnej. Ma wtedy `text_kind: unknown` (`basis: no_eli_detail`, `claimed_variant` z nazwy pliku). Pozostałe trafiają do `history_pending`. Akty bez PDF w ELI trafiają do `history_unavailable`. `--only PLIK` ogranicza wybór do listy ELI na potrzeby prób.

Aktualizacja przyrostowa korzysta z mechanizmu B06. Drugi przebieg bez zmian pomija wszystkie kroki i nie wysyła zapytań. Zmiana treści (nowy changeDate) pobiera tylko szczegóły i PDF U tego aktu. Pozostałe teksty są dowiązane, a ID jednostek, w tym powtórzone etykiety (`art-38a`, `art-38a:2`), przechodzą przez identity. Zmiana statusu pobiera szczegóły i ponownie PDF U, bo ELI nie podaje sum kontrolnych. Te same bajty zachowują poprzedni plik, więc nic nie jest ekstrahowane od nowa. Akt przechodzi wtedy z `current` do `history`, gdy budowa ma `--history`, albo wypada z wydania bez tej opcji. `diff.txt` pokazuje zakres, przejścia i zmiany statusu, przebudowane kroki z powodem (zmienione wejścia względem stanu albo `--previous`) i koszt. `state.json` (`last_run.cost`) zawiera zapytania, bajty, błędy, odmowy, czas i dysk (własne bajty i dowiązane). `release deps` wypisuje zależności kroków wyprowadzone z deklaracji wejść, np. lookup ← snapshot, units, a references ← snapshot, units, relations, versions, identity.

Próby 15 grudnia 2026 r. (katalogi przebiegów w data/candidates/night/n02, bez promocji):

- Plan dla ustaw: 6 320 historycznych, wszystkie poza wydaniem. Kategorie: 2 237 `reuse_verified`, 2 915 `needs_verification` (2 492 tylko z tekstem w JSONL lub Markdown, 423 PDF-y z nieudaną kontrolą, głównie strony wspólne kilku pozycji lub całe numery), 1 168 `fetch_eli`, 0 `no_source`. Szacunek: co najmniej 4 573 zapytania, co najmniej 44 min przy 0,58 s, ok. 1,55 GB PDF do pobrania, kopie lokalne 1,58 GB. Rozmiar tekstów jest nieznany. Plan powstaje w ok. 12 s.
- 25 ustaw z kopii lokalnych, offline: 0 zapytań, 4 s, 117 MB, stan verified. Ponowienie pominęło wszystkie kroki.
- 10 ustaw z siecią (6 z ELI, 4 z kopii lokalnych): 17 zapytań (10 szczegółów, 6 PDF, 1 obwieszczenie), 16,4 MB, 0 błędów i odmów, odstęp 1 s, 18,5 s. Ponowienie dało 0 zapytań.

Ograniczenia: każdy kandydat kopiuje 109 list rocznych (ok. 50 MB). Plan dla rozporządzeń działa (`--kinds regulation`), ale nie był uruchamiany na danych. Obwieszczenia aktów historycznych są wybierane tak jak dla bieżących. Promocję i powrót testowano tylko z tymczasowym znacznikiem. Pełne pobranie historii nie było uruchamiane.

### Tokenizer do liczenia tokenów

```sh
mkdir -p data/tokenizer
curl -fsSL https://huggingface.co/Qwen/Qwen3-Embedding-8B/resolve/main/tokenizer.json -o data/tokenizer/qwen.json
echo '83cdf8c3a34f68862319cb1810ee7b1e2c0a44e0864ae930194ddb76bb7feb8d  data/tokenizer/qwen.json' | sha256sum -c -
```
