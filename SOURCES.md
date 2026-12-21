# Źródła, licencje i pochodzenie składników (P05)

Stan na 16 grudnia 2026 r., przegląd pozycji otwartych 17 grudnia 2026 r. (S10). Ten plik jest częścią każdej paczki kodu i drzewa publicznego. Każda
paczka danych ma też własną informację w katalogu `LICENSES/` (opis niżej). Licencja nie
rozstrzyga kwestii danych osobowych, a ten dokument nie jest poradą prawną.

## W skrócie

| Składnik | Co obejmuje | Warunki | Decyzja |
|---|---|---|---|
| Kod LexScope | programy, testy, dokumentacja, WWW, katalogi JSON | MIT, [LICENSE](LICENSE) | publikowany na MIT |
| Próbka Konstytucji | `sample/constitution.jsonl` | tekst aktu poza prawem autorskim; kopia z Lexifiny na CC0 1.0 według [sample/SOURCE-LICENSE](sample/SOURCE-LICENSE) | publikowana, [opis zakresu](sample/README.md) |
| Paczka aktów | format lite-1: tekst, jednostki, trwałe ID, wersje, relacje ELI; indeks FTS5 buduje instalator u użytkownika | tekst aktów poza prawem autorskim, bez licencji; nasze opracowanie (struktura bazy, jednostki, indeksy, relacje): CC BY 4.0 w zakresie praw przysługujących autorowi | **CC BY 4.0** (decyzja 16.12.2026) |
| Paczka historii | obwieszczenia o tekście jednolitym, odesłania między jednostkami (opcjonalna) | jak paczka aktów | **CC BY 4.0** (decyzja 16.12.2026) |
| Paczka wektorów | embeddingi jednostek aktów | opracowanie z tekstów aktów i modelu na Apache-2.0: CC BY 4.0 w zakresie praw przysługujących autorowi; model ma własną licencję | **CC BY 4.0** (decyzja 16.12.2026) |
| Model MMLW | wagi, eksport ONNX, tokenizer | Apache-2.0 (karta modelu), model bazowy MIT (karta modelu), brak plików LICENSE | **nie rozpowszechniamy**, użytkownik pobiera model u źródła |
| Paczka znalezisk | publiczne opracowania usterek, także D10, D11 i nowsze | własne opracowania autora: CC BY 4.0 w zakresie praw przysługujących autorowi | **CC BY 4.0** (decyzja 16.12.2026); każdy rekord nadal wymaga zatwierdzenia redakcyjnego i oceny prywatności |
| Zależności Pythona | 50 pakietów z uv.lock | licencje otwarte (tabela niżej) | instaluje je użytkownik z PyPI, nie rozpowszechniamy ich |
| Zestaw ewaluacyjny | `tools/eval_control*.json*` | pytania wygenerowane usługą zewnętrzną, warunki nieznane | **poza wydaniem** |
| Orzeczenia | dobrowolne pobranie u użytkownika | zależnie od źródła (JUDGMENTS.md) | nie publikujemy ani tekstów, ani indeksów, ani embeddingów |
| JuDDGES `pl-nsa` | eksperymentalne pobranie z Hugging Face bezpośrednio na komputer użytkownika (S09, `sync judgments --download`) | karta zbioru: CC BY 4.0 dla opracowania, nie dla danych źródłowych; warunki danych źródłowych niezweryfikowane | **poza wydaniem**, transfer tylko z `--accept-unverified-terms juddges-pl-nsa`; nie publikujemy |

## Decyzja właściciela z 16 grudnia 2026 r.

1. Kod LexScope pozostaje na licencji MIT ([LICENSE](LICENSE)).
2. Własne opracowania danych LexScope (struktura bazy danych, podział na jednostki, indeksy,
   relacje, historia i embeddingi aktów, czyli wektory) są udostępnione na licencji
   [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.pl) w zakresie praw
   przysługujących autorowi.
3. Wszystkie własne znaleziska przeznaczone do publikacji, także D10, D11 i nowsze opracowania,
   są udostępnione na CC BY 4.0 w tym samym zakresie. Publikacja każdej pozycji nadal wymaga
   osobnego zatwierdzenia redakcyjnego i oceny prywatności (`tools/public_findings.py`,
   FINDINGS.md). Licencja go nie zastępuje.
4. Autor, nazwa projektu i adres do oznaczenia są w `tools/project.json` (blok niżej).
   Korzystający wskazują to repozytorium. Autor nie wymaga podwójnego oznaczenia własnych
   projektów: wcześniejszego repozytorium wyników badania Lean tego samego autora nie trzeba
   oznaczać osobno. Informacja o pochodzeniu zostaje, ale nie jest wymogiem oznaczenia.
   Zachowujemy informacje o pochodzeniu danych i oznaczenia wymagane dla materiałów osób
   trzecich.
5. Nazwa projektu i adres repozytorium mają jedno źródło: `tools/project.json`. NOTICE, ten
   plik, README.md i `licenses/*.md` mają bloki generowane z tego pliku
   (`.venv/bin/python -m tools.project sync`), a `tools/packages.py` wpisuje oznaczenie do
   manifestów paczek CC BY 4.0. `release export` blokuje nieaktualne bloki i zgłasza autora
   lub adres poza nimi.
6. Materiał Lexifiny zachowuje CC0 1.0 ([sample/SOURCE-LICENSE](sample/SOURCE-LICENSE) bez
   zmian), z informacją o pochodzeniu.
7. Licencja LexScope nie obejmuje tekstów aktów normatywnych (art. 4 ustawy o prawie
   autorskim) ani praw osób trzecich. Wagi modelu zachowują własną licencję i nadal nie są
   rozpowszechniane. Licencje zależności pozostają bez zmian.
8. Korpusu nie pobierano ponownie z powodu licencji.

Pełnego tekstu prawnego CC BY 4.0 nie dołączamy: sekcja 3(a)(1)(C) pozwala wskazać licencję
odnośnikiem (URI), więc notki podają nazwę licencji, adres
https://creativecommons.org/licenses/by/4.0/, opis po polsku (deed.pl) i tekst prawny
(legalcode). Tekstu licencji nie pobierano w P05.

<!-- project:attribution -->
**Oznaczenie autorstwa opracowań na CC BY 4.0:** LexScope, Mateusz Kardas, https://github.com/mateuszkardas/lexscope, CC BY 4.0
([Creative Commons Uznanie autorstwa 4.0 Międzynarodowe (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/deed.pl)). Wskaż ten adres i to, czy zmieniłeś materiał. Nazwa projektu,
autor i adres pochodzą z `tools/project.json`.
<!-- /project:attribution -->

## Podstawa prawna, na której opiera się ta macierz

- **Tekst aktów.** Ustawa z dnia 4 lutego 1994 r. o prawie autorskim i prawach pokrewnych
  (ELI DU/1994/83), art. 4: „Nie stanowią przedmiotu prawa autorskiego: 1) akty normatywne lub ich
  urzędowe projekty; 2) urzędowe dokumenty, materiały, znaki i symbole; 3) opublikowane opisy
  patentowe lub ochronne; 4) proste informacje prasowe.” Brzmienie sprawdzone w tekście
  ujednoliconym Kancelarii Sejmu z 16 października 2026 r. w lokalnym wydaniu z 15 grudnia 2026 r.
  Ustawy i rozporządzenia to pkt 1. Obwieszczenia o tekście jednolitym i metadane urzędowe
  traktujemy jako pkt 2.
- **Dane ELI i API Sejmu.** Kancelaria Sejmu jest jednostką sektora finansów publicznych, więc
  podmiotem zobowiązanym w rozumieniu art. 3 pkt 1 ustawy z dnia 11 sierpnia 2021 r. o otwartych
  danych i ponownym wykorzystywaniu informacji sektora publicznego (ELI DU/2021/1641). Art. 5
  daje każdemu prawo do ponownego wykorzystywania informacji udostępnionych w systemie
  teleinformatycznym podmiotu. Art. 11 ust. 1 pkt 1 każe publikować warunki w BIP, „jeżeli zostały
  przez niego określone”. Na stronach [api.sejm.gov.pl](https://api.sejm.gov.pl/) i
  [eli.gov.pl](https://eli.gov.pl/) (odczyt 16.12.2026) nie ma warunków, licencji ani regulaminu.
  Strona Sejmu o ponownym wykorzystywaniu odpowiedziała weryfikacją człowieka, więc warunków
  w BIP **nie sprawdzono**. Ograniczenie z art. 6 ust. 2 (prywatność, dane osobowe) dotyczy
  wszystkich danych.
- **Bazy danych.** Ustawa z dnia 27 lipca 2001 r. o ochronie baz danych (ELI DU/2001/1402),
  art. 2 ust. 1 pkt 1 i art. 6 ust. 1: producentowi bazy wymagającej istotnego nakładu przysługuje
  wyłączne prawo pobierania danych i ich wtórnego wykorzystania. Dotyczy to dwóch stron: (a) bazy
  ELI Kancelarii Sejmu, z której pobieramy całe roczniki (podstawą jest prawo z art. 5 ustawy
  o otwartych danych, warunki w BIP niesprawdzone), (b) naszych plików SQLite jako kompilacji,
  której producentem jest wydawca LexScope. Na (b) udzielono CC BY 4.0 (decyzja 16.12.2026);
  licencja nie dotyczy praw Kancelarii Sejmu do bazy ELI.
- **Teksty ujednolicone.** PDF-y tekstów ujednoliconych z ELI mają w stopce „©Kancelaria Sejmu”.
  Ta informacja zostaje w tekście jednostek bez zmian. Tekst ujednolicony nie jest tekstem
  urzędowym w rozumieniu ustawy o ogłaszaniu aktów normatywnych. Uważamy go za urzędowy materiał
  z art. 4 pkt 2, ale to **wątpliwość** do potwierdzenia przez właściciela.
- **CC BY 4.0, sekcja 3(a)(1)** ([tekst](https://creativecommons.org/licenses/by/4.0/legalcode),
  odczyt 16.12.2026): przy udostępnianiu trzeba zachować oznaczenie twórcy „w rozsądny sposób
  wskazany przez licencjodawcę (także pseudonimem, jeśli go wskazano)”, informację o prawach
  autorskich, o licencji i wyłączeniu gwarancji, URI materiału, wskazać zmiany i podać licencję
  z tekstem lub odnośnikiem. Sekcja 3(a)(2) pozwala spełnić te warunki w sposób rozsądny dla
  nośnika.
- **Dane osobowe.** Motyw 26 [RODO](https://eur-lex.europa.eu/legal-content/PL/TXT/?uri=CELEX%3A32016R0679):
  zasady ochrony danych nie mają zastosowania do informacji anonimowych, a o możliwości
  identyfikacji decydują wszystkie sposoby, co do których istnieje uzasadnione
  prawdopodobieństwo wykorzystania, w tym wyodrębnienie osoby, przy uwzględnieniu kosztu, czasu
  i dostępnej technologii. Dlatego regexy i brak trafień skanera nie dowodzą anonimowości
  (CLEANUP P03). Tekstu motywu nie pobierano ponownie w P05.

## Macierz: składnik, źródło, wersja, warunki, decyzja

| Składnik | Źródło | Wersja | Warunki | Decyzja | Dowód (data odczytu) |
|---|---|---|---|---|---|
| Kod, testy, dokumentacja | repozytorium LexScope | `pyproject.toml` 0.1.0 | MIT ([LICENSE](LICENSE), `license = "MIT"` w pyproject.toml), obejmuje „Software and associated documentation files” | publikowane na MIT | LICENSE, pyproject.toml |
| Fikstury testowe | pisane dla projektu, sygnatury zmyślone (`synthetic_signatures`) | jak kod | MIT | publikowane | tools/export_allowlist.json |
| `test_*_cases.json` | krótkie fragmenty tekstu aktów | jak kod | fragmenty aktów: art. 4 pkt 1; reszta MIT | publikowane | UNITS.md |
| `test_sync_items.json` | API ELI (`/eli/changes/acts?since=2026-12-16`), pobrane 21.12.2026, przycięte pola i listy odesłań | 418 wierszy JSON, metadane aktów | publiczne metadane ELI: art. 4 pkt 1 i 2, art. 5 ustawy o otwartych danych; wybór MIT | publikowane | SYNC.md |
| `sample/constitution.jsonl` | [Lexifina](https://github.com/lexifina/poland-law/tree/cf278f98bd13a315ac150044866e94fc9a50bf2f/konstytucja/1997/483), commit cf278f9, tekst z API ELI | DU/1997/483, 244 wiersze | tekst: art. 4 pkt 1; pozostała zawartość repozytorium Lexifiny: CC0 1.0 | publikowane z [sample/SOURCE-LICENSE](sample/SOURCE-LICENSE) bez zmian | [LICENSE Lexifiny](https://github.com/lexifina/poland-law/blob/main/LICENSE): bajtowo równy kopii na main i w cf278f9, SHA-256 b2dd022b…7f9827 (16.12.2026) |
| Tekst aktów (acts, units) | API ELI i PDF-y Dziennika Ustaw z eli.gov.pl, zastępczo dziennikustaw.gov.pl (`--alternate`) | `scope` w manifeście paczki (`as_of`, `selected`) | art. 4 pkt 1 i 2; ponowne wykorzystanie z art. 5 ustawy o otwartych danych | tekst wolny, oznaczenie źródła i daty w `LICENSES/` | strony API i ELI bez warunków (16.12.2026); BIP niesprawdzony |
| Metadane ELI (tytuły, daty, statusy, relacje) | API ELI | jak wyżej | informacja sektora publicznego, art. 5; urzędowe materiały art. 4 pkt 2 | jak wyżej | jak wyżej |
| Opracowanie aktów: podział na jednostki, flagi jakości, `lookup`, `relations`, `references`, trwałe ID, kategorie wersji | LexScope (`release build`, SYNC.md, UNITS.md, RELATIONS.md, REFERENCES.md, VERSIONS.md) | `builder` w manifeście | prawa wydawcy do opracowania i bazy danych | **CC BY 4.0**, CC BY 4.0 w zakresie praw przysługujących autorowi; teksty aktów normatywnych nie są przedmiotem prawa autorskiego | decyzja właściciela 16.12.2026 |
| Wynik OCR 68 dokumentów | Tesseract `tessdata_fast/pol.traineddata`, PyMuPDF i Poppler w czasie budowy (SYNC.md) | — | narzędzia nie są rozpowszechniane, wynik OCR to tekst aktu | jak tekst aktów, z flagą `ocr_unverified` | licencji narzędzi nie sprawdzano, bo nie wchodzą do paczek |
| Obwieszczenia i historia (history) | API ELI, PDF-y obwieszczeń | `scope` w manifeście | art. 4 pkt 1 i 2; opracowanie jak wyżej | **CC BY 4.0** dla opracowania, tekst obwieszczeń bez licencji | decyzja właściciela 16.12.2026 |
| Wektory aktów (vectors) | embeddingi jednostek modelem MMLW | `compat.model_space` w manifeście | tekst wejściowy wolny; Apache-2.0 i MIT modeli nie zastrzegają wyników | **CC BY 4.0** dla wektorów; wagi modelu poza paczką i poza tą licencją | karta modelu (16.12.2026), decyzja właściciela 16.12.2026 |
| Model sdadas/mmlw-e5-small | [Hugging Face](https://huggingface.co/sdadas/mmlw-e5-small) | rewizja 2c03d4d83448f7c780ff13883eea63abfb897055 (= `sha` w API HF 16.12.2026) | karta modelu: `license: apache-2.0`; w repozytorium nie ma pliku LICENSE ani NOTICE; trening przez destylację na 60 mln par polsko-angielskich z modeli BGE, warunki tych danych nieznane | **nie rozpowszechniamy wag ani eksportu ONNX**; użytkownik pobiera model u źródła (MODEL.md); działa FTS5 bez modelu. Paczka `model` jest tylko do użytku lokalnego i niesie tekst Apache-2.0 | `huggingface.co/api/models/sdadas/mmlw-e5-small` i README.md (16.12.2026), lokalna kopia karty |
| Model bazowy intfloat/multilingual-e5-small | [Hugging Face](https://huggingface.co/intfloat/multilingual-e5-small) | sha 614241f622f53c4eeff9890bdc4f31cfecc418b3 (16.12.2026) | karta modelu: `license: mit`; brak pliku LICENSE z informacją o prawach, której wymaga MIT | jak wyżej | API HF i README.md (16.12.2026) |
| Znaleziska z publicznego snapshotu wyników badania Lean | publiczne repozytorium wyników (snapshot 13.12.2026) | rewizja źródła w `source_revision` rekordu | według pliku LICENSE tego repozytorium: wyniki i dokumentacja na CC BY 4.0, kod MIT; ten sam autor co LexScope | **CC BY 4.0** z oznaczeniem LexScope z `tools/project.json`; osobne oznaczenie wcześniejszego repozytorium nie jest wymagane (ten sam autor), pochodzenie zostaje w `source_revision` | lokalny LICENSE i README repozytorium (16.12.2026), decyzja właściciela 16.12.2026 |
| Znaleziska z prywatnego repozytorium roboczego (D10, D11, nowsze opracowania) | prywatne repozytorium wydawcy | jak wyżej | opracowania autora; licencja nadana decyzją właściciela | **CC BY 4.0** (decyzja 16.12.2026); już nie wstrzymane z powodu licencji, publikacja każdej pozycji po zatwierdzeniu redakcyjnym i ocenie prywatności | decyzja właściciela 16.12.2026 |
| Znaleziska pochodzenia sądowego (opracowania P03) | nowe opisy problemów prawa, metoda „analiza orzecznictwa” | — | orzeczenia: art. 4 pkt 2; zbiór JuDDGES: CC BY 4.0 dla opracowania (karta zbioru), ale opracowanie nie przenosi jego treści; SAOS bez warunków | CC BY 4.0 dla nowego opisu; publikacja wyłącznie po przeglądzie P03 z oceną identyfikowalności (motyw 26); oznaczenia sprawy nie podajemy, więc gdy sens wymaga źródła, pozycja zostaje wstrzymana | CLEANUP P03, tools/judgment_sources.json |
| Zależności Pythona | PyPI według uv.lock | tabela niżej | licencje otwarte | instaluje użytkownik (`uv sync --locked`), nie rozpowszechniamy | `.venv` (dist-info), PyPI JSON (16.12.2026) |
| Morfeusz 2 i słownik SGJP | koło `morfeusz2` z PyPI, słownik `pl.sgjp.sgjp-2026.11.16` wbudowany w bibliotekę | 1.99.16 | [dwuklauzulowa BSD](http://morfeusz.sgjp.pl/doc/license/) dla programu (IPI PAN) i danych fleksyjnych potrzebnych do analizy; pełny SGJP nie jest na BSD | instaluje użytkownik (extra `semantic`), używany tylko przy zapytaniu, nic z niego nie trafia do paczek | strona licencji (16.12.2026), `Morfeusz().dict_copyright()` |
| Zestaw kontrolny `tools/eval_control.jsonl`, `tools/eval_control_review.json` | pytania z usługi SubQ, przegląd agenta (EVAL.md) | — | warunki dostawcy dla wygenerowanych tekstów nieznane | **poza drzewem publicznym** (lista `held`); testy go pomijają | EVAL.md |
| Tokenizer Qwen w SYNC.md | pobierany przez użytkownika do liczenia tokenów | SHA-256 w SYNC.md | nie wchodzi do repozytorium ani paczek | bez zmian | SYNC.md |

## Co jest w każdej paczce

Każda paczka (`lexscope-package.json`) ma pola `licence`, `licence_status`, `provenance`
(paczki CC BY 4.0 także `licence_id`, `licence_url`, `licence_scope` i `attribution`
z `tools/project.json`) oraz
listę `notices` z plikami `LICENSES/…`, ich rozmiarem i SHA-256. Pliki leżą obok manifestu
(nie w `payload/`), więc są widoczne po rozpakowaniu archiwum poza GitHubem. Podpis manifestu
obejmuje je przez sumy. Instalator sprawdza je jak pliki danych, zapisuje w magazynie
(`packages/<składnik>/<wersja>/LICENSES/`) i dowiązuje do złożonego wydania
(`releases/<wydanie>/LICENSES/<składnik>/`).

| Paczka | Pliki w `LICENSES/` | `licence_status` |
|---|---|---|
| code | `LICENSE`, `NOTICE`, `SOURCES.md`, `code.md` | `verified` |
| acts | `NOTICE`, `SOURCES.md`, `acts.md` | `cc_by_4_0` |
| history | `NOTICE`, `SOURCES.md`, `history.md` | `cc_by_4_0` |
| vectors | `NOTICE`, `SOURCES.md`, `vectors.md` | `cc_by_4_0` |
| model | `NOTICE`, `SOURCES.md`, `model.md`, `Apache-2.0.txt` | `local_only` |
| findings | `NOTICE`, `SOURCES.md`, `findings.md` | `cc_by_4_0` |

Plik `<składnik>.md` zaczyna się od danych tej paczki (składnik, wersja, data budowy, wydanie
źródłowe, stan na dzień), a dalej opisuje zakres, źródło, wymagane oznaczenia, dokonane zmiany
i zasady dalszego udostępniania. Szablony są w [licenses/](licenses/).

## Zależności Pythona (uv.lock)

Żadna zależność nie jest kopiowana do repozytorium ani do paczek. `uv sync --locked` pobiera je
z PyPI na komputerze użytkownika, który dostaje je na licencjach ich autorów. Grupa: `core`
(zawsze), `extra:audit`, `extra:semantic`, `group:dev`. Trzy pakiety instalują się tylko na
innych platformach, więc ich licencję sprawdzono na PyPI. Ten sam wykaz z metadanych trafia do
`PROVENANCE.json` każdego eksportu.

| Pakiet | Wersja | Grupa | Licencja | Źródło informacji |
|---|---|---|---|---|
| annotated-types | 0.8.0 | core | MIT | metadane i pliki licencji w .venv |
| anyio | 4.16.0 | core, extra:audit, extra:semantic | MIT | metadane i pliki licencji w .venv |
| attrs | 26.1.0 | core | MIT | metadane i pliki licencji w .venv |
| certifi | 2026.11.20 | core | MPL-2.0 | metadane i pliki licencji w .venv |
| cffi | 2.1.1 | core | MIT-0 | metadane i pliki licencji w .venv |
| click | 8.5.1 | core, extra:audit, extra:semantic | BSD-3-Clause | metadane i pliki licencji w .venv |
| colorama | 0.4.6 | extra:audit, extra:semantic (tylko Windows) | BSD-3-Clause (PyPI: klasyfikator BSD License; LICENSE.txt w tagu 0.4.6) | PyPI, 2026-12-16 |
| cryptography | 51.0.1 | core | Apache-2.0 OR BSD-3-Clause | metadane i pliki licencji w .venv |
| filelock | 4.6.1 | extra:audit, extra:semantic | MIT | metadane i pliki licencji w .venv |
| flatbuffers | 26.12.11 | extra:semantic | Apache 2.0 | metadane i pliki licencji w .venv |
| fsspec | 2026.9.0 | extra:audit, extra:semantic | BSD-3-Clause | metadane i pliki licencji w .venv |
| h11 | 0.16.0 | core, extra:audit, extra:semantic | MIT | metadane i pliki licencji w .venv |
| hf-xet | 1.8.2 | extra:audit, extra:semantic | Apache-2.0 | metadane i pliki licencji w .venv |
| httpcore | 1.0.9 | core | BSD-3-Clause | metadane i pliki licencji w .venv |
| httpcore2 | 2.18.1 | extra:audit, extra:semantic | BSD-3-Clause | metadane i pliki licencji w .venv |
| httpx | 0.29.0 | core | BSD-3-Clause | metadane i pliki licencji w .venv |
| httpx-sse | 0.4.3 | core | MIT | metadane i pliki licencji w .venv |
| httpx2 | 2.18.1 | extra:audit, extra:semantic | BSD-3-Clause | metadane i pliki licencji w .venv |
| httpx2-jsfetch | 1.0 | extra:audit, extra:semantic (tylko Emscripten/Pyodide) | BSD-3-Clause (PyPI: License-Expression) | PyPI, 2026-12-16 |
| huggingface-hub | 2.7.0 | extra:audit, extra:semantic | Apache-2.0 | metadane i pliki licencji w .venv |
| idna | 3.22 | core, extra:audit, extra:semantic | BSD-3-Clause | metadane i pliki licencji w .venv |
| jsonschema | 4.26.0 | core | MIT | metadane i pliki licencji w .venv |
| jsonschema-specifications | 2025.9.1 | core | MIT | metadane i pliki licencji w .venv |
| mcp | 1.30.0 | core | MIT | metadane i pliki licencji w .venv |
| morfeusz2 | 1.99.16 | extra:semantic | BSD-2-Clause (program i dane fleksyjne SGJP do analizy; strona licencji i dict_copyright()) | metadane w .venv + strona licencji, 2026-12-16 |
| numpy | 2.5.5 | extra:semantic | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | metadane i pliki licencji w .venv |
| onnxruntime | 1.32.0 | extra:semantic | MIT License | metadane i pliki licencji w .venv |
| packaging | 26.4 | extra:audit, extra:semantic | Apache-2.0 OR BSD-2-Clause | metadane i pliki licencji w .venv |
| protobuf | 7.37.0 | extra:semantic | BSD-3-Clause | metadane i pliki licencji w .venv |
| pyarrow | 26.0.1 | extra:audit | Apache-2.0 | metadane i pliki licencji w .venv |
| pycparser | 3.12 | core | BSD-3-Clause | metadane i pliki licencji w .venv |
| pydantic | 2.14.4 | core | MIT | metadane i pliki licencji w .venv |
| pydantic-core | 2.50.5 | core | MIT | metadane i pliki licencji w .venv |
| pydantic-settings | 2.16.4 | core | MIT | metadane i pliki licencji w .venv |
| pyjwt | 2.15.1 | core | MIT | metadane i pliki licencji w .venv |
| pypdfium2 | 5.15.2 | core | BSD-3-Clause, Apache-2.0 (PDFium i jego składniki: pliki BUILD_LICENSES w wheelu, m.in. FreeType FTL, ICU, libjpeg-turbo, zlib) | metadane i pliki licencji w .venv |
| python-dotenv | 1.2.4 | core | BSD-3-Clause | metadane i pliki licencji w .venv |
| python-multipart | 0.0.34 | core | Apache-2.0 | metadane i pliki licencji w .venv |
| pywin32 | 312 | core (tylko Windows) | PSF-2.0 (PyPI: license PSF, klasyfikator PSF License) | PyPI, 2026-12-16 |
| pyyaml | 6.0.5 | extra:audit, extra:semantic | MIT | metadane i pliki licencji w .venv |
| referencing | 0.37.0 | core | MIT | metadane i pliki licencji w .venv |
| rpds-py | 2026.9.1 | core | MIT | metadane i pliki licencji w .venv |
| ruff | 0.17.7 | group:dev | MIT | metadane i pliki licencji w .venv |
| sse-starlette | 4.0.0 | core | BSD-3-Clause | metadane i pliki licencji w .venv |
| starlette | 1.10.0 | core | BSD-3-Clause | metadane i pliki licencji w .venv |
| tokenizers | 0.23.3 | extra:audit, extra:semantic | Apache-2.0 (tylko klasyfikator w METADATA, koło nie ma pliku licencji) | metadane w .venv |
| tqdm | 4.70.1 | extra:audit, extra:semantic | MPL-2.0 AND MIT | metadane i pliki licencji w .venv |
| truststore | 0.10.5 | extra:audit, extra:semantic | MIT | metadane i pliki licencji w .venv |
| typing-extensions | 4.16.0 | core, extra:audit, extra:semantic | PSF-2.0 | metadane i pliki licencji w .venv |
| typing-inspection | 0.4.5 | core | MIT | metadane i pliki licencji w .venv |
| uvicorn | 0.57.0 | core | BSD-3-Clause | metadane i pliki licencji w .venv |

Dowody z PyPI (16.12.2026): `https://pypi.org/pypi/colorama/0.4.6/json`,
`https://raw.githubusercontent.com/tartley/colorama/0.4.6/LICENSE.txt`,
`https://pypi.org/pypi/httpx2-jsfetch/1.0/json`, `https://pypi.org/pypi/pywin32/312/json`.
Morfeusz: `http://morfeusz.sgjp.pl/doc/license/`.

## Pozycje niewyjaśnione i decyzje właściciela

1. **Licencja opracowania danych** (acts, history, vectors): rozstrzygnięte 16.12.2026,
   CC BY 4.0 w zakresie praw autora (`licence_status: cc_by_4_0`).
2. **Znaleziska z publicznego snapshotu**: rozstrzygnięte 16.12.2026. Oznaczenie i adres
   z `tools/project.json`; osobne oznaczenie wcześniejszego repozytorium tego samego autora nie
   jest wymagane.
3. **Znaleziska z prywatnego repozytorium** (D10, D11 i nowsze): licencja rozstrzygnięta
   16.12.2026 (CC BY 4.0). Pozostaje przegląd redakcyjny i ocena prywatności każdej pozycji
   (stan 17.12.2026: przegląd prywatności S04–S05 zakończony dla 458 rekordów wydania
   0.1.0-beta.1, ocena wyłącznie przez AI, bez przeglądu prawnika; 11 rekordów wstrzymanych,
   w tym 1 do decyzji właściciela. Żadna ocena AI nie gwarantuje anonimowości).
   Warunki dostawców modeli użytych przy pracy (README publicznego snapshotu wymienia SubQ
   Savant i Snap, TypeSafe Jev, lokalny Qwen i Claude) nie zostały sprawdzone w P05;
   właściciel udzielił licencji w zakresie przysługujących mu praw.
4. **Warunki ponownego wykorzystania danych Kancelarii Sejmu w BIP**: niesprawdzone (strona
   za weryfikacją człowieka). Strony API i ELI nie podają warunków.
5. **„©Kancelaria Sejmu” w tekstach ujednoliconych**: przyjęto art. 4 pkt 2, do potwierdzenia.
6. **Wagi modelu**: karta deklaruje Apache-2.0, ale brak pliku LICENSE, informacji o prawach
   wymaganej przez MIT modelu bazowego i warunków danych treningowych. Decyzja: nie
   rozpowszechniać, użytkownik pobiera model u źródła. Od S08 robi to `setup
   --model-download` z przypiętej rewizji (MODEL.md). Wydanie danych (`lexscope-release.json`)
   odrzuca paczkę `model`. Braki w dokumentacji licencji modelu pozostają otwarte.
7. **Zestaw kontrolny**: warunki SubQ dla wygenerowanych pytań nieznane. Poza wydaniem.
8. **Narzędzia OCR** (Tesseract, PyMuPDF, Poppler): licencji nie sprawdzano, bo nie są
   rozpowszechniane. Jeśli kiedyś trafią do paczki, trzeba to zrobić.
9. **Dane osobowe w aktach** (podpisy, nazwiska w aktach indywidualnych w Dzienniku Ustaw):
   informacje publiczne z urzędowej publikacji. Ich ponowne wykorzystanie ogranicza art. 6
   ust. 2 ustawy o otwartych danych. Oceny per akt nie wykonano.
10. **JuDDGES `pl-nsa`** (S09): karta zbioru udziela CC BY 4.0 na opracowanie („the actual
    packaging of these data”), pole licencji w metadanych repozytorium jest puste, a prawa do
    danych źródłowych (CBOSA, orzeczenia.nsa.gov.pl) nie są ocenione. Dlatego pobranie jest
    eksperymentalne i wymaga `--accept-unverified-terms`. Nie dotyczy wydania LexScope: nie rozpowszechniamy
    zbioru ani niczego, co z niego powstaje u użytkownika.

Przegląd 17.12.2026 (S10): pozycje 1 i 2 pozostają rozstrzygnięte. Pozycje 3–9 nie zostały
rozstrzygnięte faktami z repozytorium i pozostają otwarte; w 3 i 6 dopisano stan prac.
Pozycja 10 jest nowa.
