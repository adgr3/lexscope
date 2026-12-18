# Zestaw kontrolny rankingu (C02, część 1)

`tools/eval_control.jsonl` to odłożony zestaw pytań do oceny wyszukiwania. Nie służy do strojenia. Zestaw roboczy 24 przykładów zostaje w `tools/evaluate.py`. Żaden cel zestawu kontrolnego nie ma tej samej pary (akt, etykieta) co zestaw roboczy.

**Poza wydaniem publicznym.** Pytania wygenerowała i oceniła zewnętrzna usługa modelowa, a jej warunki dalszego udostępniania wygenerowanych tekstów nie są udokumentowane ([SOURCES.md](SOURCES.md)). Dlatego `tools/eval_control.jsonl` i `tools/eval_control_review.json` są wstrzymane w `tools/export_allowlist.json` i nie ma ich w drzewie publicznym ani w paczkach. Bez nich testy zestawu kontrolnego są pomijane, `evaluate --set dev` działa, a `--set control` kończy się komunikatem o braku zestawu. Kod budowy i walidacji zostaje, więc zestaw można odtworzyć własnym kluczem (niżej).

## Zawartość

244 rekordy: 217 pytań z odpowiedzią (241 celów) i 27 bez odpowiedzi. 17 dziedzin, każda ma od 12 do 17 rekordów, czyli najwyżej 7%. Style: `question` 92, `keywords` 61, `colloquial` 33, `address` 24, `no_diacritics` 19, `typo` 15. Trudność według generatora: easy 53, medium 151, hard 40.

Rekord zawiera pola `id`, `question`, `domain`, `style`, `difficulty`, `answerable`, `targets` (puste przy braku odpowiedzi), `reason` (tylko przy braku odpowiedzi) oraz `provenance`.

## Cele bez identyfikatorów jednostek

Cel to `eli`, `label` i `occurrence` (numer kolejny jednostek o tej samej etykiecie w akcie, w kolejności źródła, od 1). Dalej `sha256` znormalizowanego tekstu jednostki i `quote`, czyli dosłowny fragment do 200 znaków. Normalizacja to Unicode NFC i zamiana każdego ciągu białych znaków, w tym `\f`, na jedną spację. Cytat jest podciągiem tekstu po normalizacji. `primary: true` oznacza jednostkę, z której wygenerowano pytanie. `primary: false` oznacza inną jednostkę z tą samą normą. Najczęściej jest to kopia przepisu w akcie zmieniającym lub w starszym tekście jednolitym, rzadziej przepis równoważny w innym akcie. Ocena ścisła liczy tylko cele główne, łagodna liczy wszystkie.

Etykiety pochodzą z obecnego `units.sqlite`. Spłaszczone indeksy górne zostają w etykiecie, np. `Art. 2112` to art. 211² k.s.h. Gdy podział zmieni etykiety, `resolve()` w `tools/eval_control.py` szuka jednostki w tym samym akcie po skrócie tekstu. Wynik podaje jako `by_hash_only`.

```sh
.venv/bin/python -m tools.eval_control --release data/releases/2026-12-15
.venv/bin/python -m unittest test_eval_control -v
LEXSCOPE_RELEASE=data/releases/2026-12-15 .venv/bin/python -m unittest test_eval_control -v
```

## Jak powstał

1. **Próbkowanie**: `tools/eval_control_build.py sample`, ziarno 20261215. Dla każdej dziedziny wybrano 2–5 głównych ustaw (U) i jednostki z trzech przedziałów długości: 3 krótkie (200–700 znaków), 5 średnich (700–3000) i 2 długie (3000–15000). Do tego jedna jednostka z powtórzoną etykietą, o ile była, i 3 jednostki z innych aktów dobranych wzorcem tytułu. Daty aktów sięgają od 1960 do 2024 r. Pominięto jednostki uchylone i nowelizujące, przepisy o wejściu w życie, nagłówki „Początek” oraz cele zestawu roboczego. Razem 230 kandydatów.
2. **Generowanie**: SubQ Savant `subq-savant-1.4`, reasoning_effort low, po 8 jednostek na zapytanie. Każda jednostka dostała z góry wylosowany styl i poziom podobieństwa słów. Przy `low` model miał omijać charakterystyczne słownictwo przepisu. Savant pisał pytanie i cytat, a 6 jednostek oznaczył jako nieprzydatne. Cytaty sprawdzono lokalnie i w razie potrzeby przycięto do najdłuższego dosłownego fragmentu.
3. **Weryfikacja**: SubQ Snap `subq-snap-1.3`. Dla każdego pytania zebrano lokalnie do 8 konkurencyjnych jednostek: 6 pierwszych z trybu hybrydowego i 4 z FTS (`tools.retrieval.Finder`), po usunięciu powtórzeń. Snap ocenił typu tak/nie, czy jednostka sama odpowiada na pytanie. Ocenił też, czy pytanie jest naturalne. Progi: cel główny p ≥ 0,7 (odpadły 2). Konkurent z p ≥ 0,8 zostaje dodatkowym celem. Pytanie z więcej niż 3 takimi konkurentami uznano za niejednoznaczne (odpadło 1). Snap rzadko odrzucał cel: 218 z 224 miało p ≥ 0,9. Jest więc pobłażliwy, a selekcję w praktyce robił przegląd ręczny.
4. **Przegląd ręczny**: agent Claude (claude-opus-5-5) przejrzał wszystkie pytania w skrócie. Z pełnym tekstem celu sprawdził 68 pytań: wszystkie 38 z dodatkowymi celami i 30 losowych lub poprawionych. W zestawie zostało 64 z nich. Odrzucił 4 pytania. Poprawił 4 pytania, w tym dwa numery w pytaniach adresowych. Odrzucił dodatkowe cele w 16 pytaniach (np. inny rodzaj kary, przepis o wejściu w życie, CIT zamiast PIT). Werdykty są w `tools/eval_control_review.json` (`hand_review`, `drop`, `edit`). Trafiają też do `provenance.hand_review`.
5. **Pytania bez odpowiedzi** (27) napisał ręcznie agent Claude. Dotyczą prawa obcego, fikcyjnych instytucji, prawa miejscowego, dokumentów prywatnych oraz faktów, których przepisy nie regulują. Każde sprawdzono w ten sam sposób: top 10 z trybu hybrydowego i FTS, potem Snap dla każdej jednostki. Wszystkie mają maksimum p < 0,5. Najbliżej był „Kto jest obecnie ministrem zdrowia?” (0,44), bo podpisy ministrów występują pod rozporządzeniami.

Koszt SubQ: 280 wywołań, 1 198 226 tokenów wejścia i 169 836 tokenów wyjścia. Savant zużył 167 263 / 169 836, Snap 1 030 963 / 0. Do tego jedno próbne wywołanie Snap (570 tokenów). API nie zwróciło pól kosztu.

## Odtworzenie

```sh
P=.venv/bin/python; R=data/releases/2026-12-15
$P -m tools.eval_control_build sample "$R"
SUBQ_AI_API_KEY=... $P -m tools.eval_control_build generate "$R"
SUBQ_AI_API_KEY=... $P -m tools.eval_control_build check "$R" --model data/models/mmlw
$P -m tools.eval_control_build assemble "$R"
```

Odpowiedzi trafiają do `data/c02-subq-cache/`, a zużycie do `data/c02-subq-usage.json`. Oba są poza Gitem. Z pełną pamięcią podręczną przebudowa nie łączy się z siecią. Limit wynosi 3 mln tokenów wejścia i 300 tys. wyjścia. Testy i późniejsza ewaluacja nie wywołują SubQ.

## Znane ograniczenia

- Pytania pisał jeden model na podstawie gotowego przepisu. Bywają dłuższe i bardziej precyzyjne niż prawdziwe zapytania. Często powtarzają element treści, np. liczbę albo nazwę organu. Pytania potoczne są nieco literackie.
- Dodatkowe cele brano tylko z top 10 obecnego wyszukiwania, więc mogą istnieć inne poprawne jednostki. Lekko faworyzuje to obecny tryb hybrydowy: w teście dymnym 167 trafień w top 10 przy celach głównych i 170 przy wszystkich.
- Snap prawie zawsze potwierdzał cel, więc nie jest niezależnym filtrem jakości. Pełny przegląd tekstu objął 64 z 217 pytań.
- Dziedziny przypisano po tytule aktu. Część aktów spoza głównych ustaw trafiła do dziedziny luźno, np. fundacja rodzinna i kredyt mieszkaniowy do prawa rodzinnego.
- Pytania adresowe stanowią 10%. Część dotyczy etykiet ze spłaszczonym indeksem górnym. Pytania nie wskazują daty stanu prawnego. Teksty przyszłe (nawias `<…>`) mogą być celem dodatkowym.
- Trudność ocenił generator. Nie jest zmierzona.

Test dymny obecnego `Finder.find` (top 10, cele główne lub dodatkowe, 217 pytań) dał: FTS 2, wektory 151, hybryda 170. Hybryda miała top 1 w 84 pytaniach i MRR@10 równe 0,522. FTS z warunkiem AND wszystkich słów prawie nie radzi sobie z pełnymi pytaniami. To nie jest raport C02.

# Raport C02, część 2: porównanie trybów wyszukiwania

## Metoda

`python -m tools.evaluate R M [--set dev|control|all] [--split tune|held_out] [--modes ...] [--json OUT]`. Każde pytanie przechodzi przez `Explorer.find`, czyli tę samą funkcję co CLI, MCP i WWW, z limitem 10. Każdy tryb działa w osobnym podprocesie, więc szczyt RSS (`ru_maxrss`) i zimny start dotyczą tylko tego trybu. Tryby tekstowe startują bez modelu i wektorów, jak instalacja Basic.

- `text`: FTS5, wszystkie słowa. Gdy żaden fragment nie ma wszystkich słów, BM25 dowolnego słowa kluczowego (`relaxed: true`).
- `inflected` (nowy, „odmiany”): FTS, odmiany z Morfeusza i fraza, fuzja RRF z priorytetami źródeł. Czyli tryb hybrydowy bez wektorów.
- `semantic`: same wektory MMLW.
- `hybrid`: `inflected` i wektory.

Trafienie liczy się tylko wtedy, gdy zwrócony fragment jest jednostką celu. Sama etykieta nie wystarcza. Ocena ścisła liczy cel główny, łagodna każdy cel. Metryki: top1, top10 (hit@10) i MRR@10 na pytaniach z odpowiedzią. Czas to mediana i p95 pojedynczego zapytania po jednym zapytaniu rozgrzewającym. Zimny start obejmuje import, otwarcie indeksów i wektorów oraz pierwsze zapytanie.

Sprzęt: AMD Ryzen 9 9950X (32 wątki), 60 GB RAM, Linux 7.0, Python 3.12.13. Tylko CPU (onnxruntime, 3 wątki). Maszyna była poza tym bezczynna (load avg ok. 1). Pliki wydania leżały już w pamięci podręcznej systemu, więc zimny start z dysku byłby dłuższy (nie mierzono).

## Zestaw roboczy (dev) naprawiony

Cele 24 przykładów w `tools/evaluate.py` (`DEV`) to teraz trwałe `unit_id` i dosłowny cytat. `resolve_targets` sprawdza, czy jednostka jest bieżąca, czy cytat jest w jej tekście i czy etykieta się zgadza. Oba przypadki sportu wskazują różne jednostki: `DU/2010/857:art-38a` (pumptracki) i `DU/2010/857:art-38a:2` (sędzia sportowy). Wcześniej zaliczał je którykolwiek art. 38a. Na obecnym wydaniu wyniki dev przed zmianą rankingu były takie same jak dawny pomiar po etykiecie: text 2/2, semantic 6/12, hybrid 7/15.

## Zmiany rankingu i podział tune / held_out

Zestaw kontrolny ma stały podział `eval_control.split()` (SHA-256 z `c02-split:` + id): `tune` to 52 pytania z odpowiedzią i 2 bez, `held_out` to 165 z odpowiedzią i 25 bez. Do decyzji użyto tylko dev i `tune`. Na `held_out` nic nie stroiłem.

1. **Waga wektorów w fuzji 1,3 → 2,0** (`Finder.WEIGHTS`). Siatka na dev+tune: waga {1,3; 2; 3} × k RRF {15; 60} oraz priorytet U {1,0; 1,28}. Waga 2 poprawiła dev (top1 7→9, MRR 0,394→0,440) i tune (top1 19→20, top10 38→39, MRR 0,489→0,509). Waga 3 nie była lepsza w top10 na tune, a k=60 wypadło gorzej. Zysk na tune to 1–2 pytania, więc to słaby sygnał, choć w tym samym kierunku na obu zbiorach.
2. **Tryb text bez wyników wszystkich słów przechodzi na BM25 dowolnego słowa** i zwraca `relaxed: true`. To standardowy fallback bez parametrów. Gdy AND coś znajduje, nic się nie zmienia. WWW pokazuje wtedy dopisek „żaden fragment nie zawiera wszystkich słów”.

Adresy działają jak dotąd. `art. 52 kp` daje Art. 52 DU/1974/141, a `DU/2010/857 art 38a` dwa różne fragmenty.

### Wynik na nietkniętym `held_out` (165 pytań z odpowiedzią)

| tryb | przed: ścisłe top1 / top10 / MRR | po: ścisłe top1 / top10 / MRR | przed: łagodne | po: łagodne |
|---|---|---|---|---|
| text | 1 / 1 / 0,006 | 43 / 76 / 0,333 | 1 / 1 / 0,006 | 45 / 76 / 0,340 |
| inflected | 31 / 83 / 0,282 | bez zmian | 31 / 84 / 0,284 | bez zmian |
| semantic | 74 / 113 / 0,523 | bez zmian | 76 / 114 / 0,532 | bez zmian |
| hybrid | 65 / 131 / 0,529 | 79 / 128 / 0,575 | 65 / 132 / 0,532 | 80 / 129 / 0,580 |

Hybryda zyskała w top1 (+15) i MRR (+0,05), ale straciła 3 pytania w top10. Teraz ma top1 lepsze niż same wektory (80 wobec 76), a wcześniej gorsze.

## Pełne tabele po zmianach

Kontrolny, 217 pytań z odpowiedzią (`data/c02-report.json`; stan przed zmianami w `data/c02-report-before.json`):

| tryb | ścisłe top1 | top10 | MRR | łagodne top1 | top10 | MRR | mediana ms | p95 ms | RSS MB | zimny start s |
|---|---|---|---|---|---|---|---|---|---|---|
| text | 52/217 | 98/217 | 0,316 | 54/217 | 100/217 | 0,321 | 28 | 82 | 54 | 0,9 |
| inflected | 40/217 | 99/217 | 0,264 | 41/217 | 100/217 | 0,268 | 148 | 354 | 114 | 1,0 |
| semantic | 90/217 | 148/217 | 0,500 | 95/217 | 151/217 | 0,517 | 44 | 83 | 1904 | 2,2 |
| hybrid | 98/217 | 165/217 | 0,554 | 100/217 | 168/217 | 0,563 | 185 | 396 | 1923 | 2,2 |

Przed zmianami: text 2/2/0,009, hybrid ścisłe 83/167/0,514 i łagodne 84/170/0,522, czasy text 0,8/24 ms i hybrid 184/387 ms. Pozostałe tryby bez zmian.

Dev, 24 pytania (`data/c02-dev.json`, ścisłe = łagodne):

| tryb | top1 | top10 | MRR | mediana ms | p95 ms | RSS MB |
|---|---|---|---|---|---|---|
| text | 4 | 6 | 0,208 | 15 | 60 | 46 |
| inflected | 2 | 9 | 0,192 | 42 | 172 | 92 |
| semantic | 6 | 12 | 0,331 | 40 | 100 | 1902 |
| hybrid | 9 | 15 | 0,440 | 84 | 211 | 1912 |

Hybryda jest wolniejsza na zestawie kontrolnym niż na dev, bo dłuższe pytania dają do 10 słów × 24 odmiany w zapytaniu OR. Wektory zajmują ok. 1,9 GB RSS, bo float16 z npz są trzymane jako float32.

### Według stylu (hybrid, łagodne top1 / top10 / n)

adresowe 15/22/24, potoczne 6/14/28, słowa kluczowe 30/47/52, bez polskich znaków 2/7/17, pytania 41/66/81, literówki 6/12/15. Same wektory bez polskich znaków dają 1/5/17, FTS 4/7/17. Najsłabsze dziedziny w hybrydzie (top1/n): ruch drogowy i transport 3/14, ubezpieczenia społeczne 3/13, podatki 4/14. Przy 11–14 pytaniach na dziedzinę to tylko orientacja.

### Pytania bez odpowiedzi (27)

Żaden tryb nie zwraca pustej listy. Przed zmianą text dawał pustą listę w 26 z 27, ale też przy 215 z 217 pytań z odpowiedzią, więc nie był to sygnał. Najlepiej rozdziela podobieństwo kosinusowe pierwszego trafienia wektorowego (`similarity`). AUC wynosi 0,845 dla semantic i 0,841 dla hybrid. Mediana to 0,930 przy pytaniach z odpowiedzią i 0,900 bez odpowiedzi, a maksimum bez odpowiedzi 0,952. Próg zachowujący 95% pytań z odpowiedzią (0,895) odrzuca 44% pytań bez odpowiedzi, a próg 90% (0,901) odrzuca 52%. Wynik RRF hybrydy ma AUC 0,78. To za mało na funkcję „brak pewnej odpowiedzi”, więc jej nie wdrożyłem. Pole `similarity` jest teraz w wynikach dla klientów.

## Przykłady błędów (pierwsze miejsce zamiast celu)

| tryb | pytanie (skrót) | cel | na 1. miejscu |
|---|---|---|---|
| hybrid | c002 „Czy skargę lub wniosek można złożyć w interesie innej osoby…” | DU/1960/168:art-221 (k.p.a.) | DU/2018/1693:art-194 (tekst art. 194 k.p.c. w innym akcie), celu brak w top 50 |
| hybrid | c007 (literówki) „czy adwokat musi doręczć pismo drugiej stronie…” | DU/2002/1270:art-66:2 | DU/2002/1270:art-46, ten sam akt, sąsiedni przepis |
| hybrid | c009 „Kto odpowiada za … centralnego wykazu wydanych dokumentów tożsamości” | DU/2010/1131:art-55 | DU/2020/205:par-6, rozporządzenie |
| hybrid | c013 (potoczne) „Kupiłam od Skarbu Państwa grunt na raty…” | DU/1991/464:art-45 | DU/1989/55:art-1:2, nowelizacja ustawy o scalaniu |
| hybrid | c014 (potoczne) „Jakie studia trzeba skończyć, żeby zdobyć pełne uprawnienia do projektowania?” | DU/1994/414:art-14 | DU/2019/1359:par-3, rozporządzenie o studiach |
| semantic | c005 „rejestr związków międzygminnych zgłoszenie wojewody kwalifikowany podpis” | DU/1990/95:art-68 | DU/2018/1480:art-44 (tachografy) |
| semantic | c002, c007, c009, c013 | jak wyżej | podobne pomyłki, cel poza top 10 |
| text | c001 „Do kiedy można zawrzeć ugodę przed organem administracji…” | DU/1960/168:art-115 | DU/2005/684:art-16 |
| text | c006 (adres) „art. 65 p.p.s.a. – co robi sąd, gdy nie może doręczyć elektronicznie” | DU/2002/1270:art-65:2 | DU/1964/296:art-1133 (k.p.c.) |
| text | c010 „nadzór wojewody nad gminami dowody osobiste organ odwoławczy” | DU/2010/1131:art-9 | DU/2010/1131:art-53b, ten sam akt |
| text | c011 „Jakie organy wchodzą w skład okręgowej izby pielęgniarek i położnych?” | DU/2011/1038:art-7 | DU/2012/182:par-10 |
| inflected | c012 (potoczne) „…pracować jako ratownik w Polsce, ale mam dyplom z kraju spoza Unii” | DU/2022/2705:art-7 | DU/2018/1668:art-347a |

**Błąd, którego nie poprawiłem: c002.** Odpowiedź jest w § 3 art. 221 k.p.a. („w interesie … innej osoby za jej zgodą”). Ten artykuł ma jeden wektor, zdominowany przez § 1 o konstytucyjnym prawie do skarg. Słowa pytania są pospolite, a odmiany „zgodę/zgodą” nie wystarczają. Cel jest poza top 50 we wszystkich trybach. Pomogłyby wektory na poziomie paragrafów lub ustępów, ale to wymaga przebudowy wektorów (GPU). W tym zadaniu jej nie robiłem.

## Podgląd długich jednostek

Podgląd liczy wspólna funkcja `tools.retrieval.excerpt`. Korzystają z niej CLI, MCP i WWW.

- Trafienie z dalszego fragmentu wektorowego (`token_offset` > 0): `chunk_span` koduje tokenizerem modelu prefiks znormalizowanego tekstu, ten sam co przy budowie `cls-v1-416-32`, aż do tokenu `token_offset`. Na 2400 jednostkach podział sprawdzono zgodnie z zapisanymi offsetami. Offset tokenu daje dokładny początek w znakach. Powyżej 32 tys. znaków prefiksu (kilka bardzo długich jednostek) pozycja jest szacowana ze stosunku znaków do tokenów.
- Trafienie FTS albo słowa zapytania wewnątrz fragmentu: okno 380 znaków zaczyna się przy miejscu, gdzie mieści się najwięcej różnych słów zapytania, także odmian w trybach inflected i hybrid. Dzieje się tak tylko wtedy, gdy te słowa nie mieszczą się już w początkowym oknie.
- Cięcie przy spacjach, wielokropki po obciętych stronach. Nowe pola: `preview_offset` (pozycja w surowym tekście, do `get_unit`/`unit --offset`), `preview_from` (`start`, `chunk`, `terms`), `score` i `similarity`. WWW oznacza takie wyniki dopiskiem „fragment z dalszej części” i otwiera stronę czytnika zawierającą fragment.

Przykład `sprostowanie świadectwa pracy przez sąd pracy`, art. 97 k.p. (`token_offset` 384). Dawniej podgląd zaczynał się od „Art. 97. § 1. W związku z rozwiązaniem lub wygaśnięciem stosunku pracy…”. Teraz zaczyna się od „… przez pracodawcę o odmowie sprostowania świadectwa pracy, żądanie sprostowania świadectwa pracy wnosi się do sądu pracy. § 3. …”. Zrzuty: `data/c02-preview-desktop.png`, `data/c02-preview-mobile.png`.

Koszt podglądu to ok. +8 ms mediany i +40 ms p95 w trybie semantic (dokładna tokenizacja ok. 3 fragmentów na zapytanie). Przy okazji `identity.annotate` dostał `CROSS JOIN`, żeby planista używał indeksu `by_fragment`. Wcześniej przeglądał wszystkie rewizje wydania (ok. 45 ms na każde `find`).

## Zastrzeżenia

- Pytania pisał model językowy na podstawie przepisu celu. Często powtarzają jego słownictwo, co sprzyja FTS i wektorom.
- Dodatkowe cele brano z top 10 hybrydy sprzed zmian, co faworyzuje hybrydę. Różnica ścisłe/łagodne to 2–5 pytań.
- Snap weryfikował łagodnie. Pełny tekst przejrzano ręcznie w 64 z 217 pytań.
- Na dziedzinę przypada 11–14 pytań, na styl 15–81. Różnice o 1–3 pytania mieszczą się w szumie. Tune ma tylko 52 pytania, a wybór wagi opiera się na 1–2 pytaniach tune i 2 pytaniach dev.
- Czasy mierzono na jednej, szybkiej maszynie z danymi w pamięci podręcznej systemu.

## Co dalej (z danych)

1. **Adresy z nazwą ustawy**: „art. 30a ustawy o transporcie drogowym”, „art. 65 p.p.s.a.”. Pytań adresowych jest 24 i hybryda ma w nich top1 15. Parser zna dziś tylko skróty kodeksów i DU/rok/poz.
2. **Pytania bez polskich znaków**: hybryda 2/17 w top1, wektory 1/17. Pomoże przywracanie znaków (np. przez Morfeusza lub słownik form z FTS) przed kodowaniem zapytania.
3. **Odmiany rozmywają BM25**: inflected ma gorsze top1 niż zwykłe OR (held_out 31 wobec 45) i medianę 148 ms. Warto ograniczyć odmiany do form częstych, dać wagę formie z zapytania albo osobne BM25 na lemat. Wektory paragrafów (c002) wymagają przebudowy.
