# Wektory przyrostowe (C03)

Indeks wektorów jest adresowany treścią. Każdy fragment (chunk) ma klucz liczony wyłącznie z tego, co wyznacza jego wektor. Budowa dla zmienionego units.sqlite liczy klucze wszystkich fragmentów, bierze gotowe wektory dla znanych kluczy i liczy na GPU tylko brakujące. Kod: [tools/vecstore.py](tools/vecstore.py) (numpy i tokenizers, bez torcha), enkoder GPU w [tools/vectors.py](tools/vectors.py), testy w test_vecstore.py.

## Klucz fragmentu

```
klucz = SHA-256( "chunk-key-v1\n" + canonical_json(tożsamość przestrzeni) + "\n"
                 + identyfikatory tokenów sekwencji jako uint32 little-endian )[:16 bajtów]
tożsamość przestrzeni = {recipe, model, revision, weights (SHA-256 model.safetensors),
                         format, window 416, stride 384, prefix_tokens 88, pooling cls,
                         normalize, dtype float16, dim, passage_prefix "passage: "}
sekwencja = [<s>] + tokeny("passage: " + tytuł aktu + " " + etykieta + " ")[:88]
            + tokeny(" ".join(body.split()))[offset : offset + 416] + [</s>]
```

Sekwencja to dokładnie wejście enkodera. Klucz obejmuje więc prefiks, tytuł i etykietę w postaci osadzonej (po obcięciu do 88 tokenów) oraz okno tekstu. Zmiana tytułu poza 88. tokenem nie zmienia wektora ani klucza. Do klucza nie wchodzą rowid, ID fragmentu, suma units.sqlite ani kolejność budowy. Ten sam tekst pod tym samym tytułem i etykietą daje jeden klucz. Wektor liczy się raz, nawet gdy występuje w kilku miejscach (aktywne wydanie: 459 856 fragmentów, 459 770 kluczy). Suma tokenizera nie wchodzi do klucza, bo klucz zawiera już identyfikatory tokenów. Pozostaje w manifeście i retrieval nadal ją sprawdza. Podział na tokeny przez `tokenizers` daje identyczne sekwencje jak dotychczasowy `Encoder.chunks` z transformers: sprawdzono to na 2 890 jednostkach (5 568 fragmentów, w tym akty o najdłuższych tytułach), a klucze są takie same w .venv (tokenizers 0.23.3) i data/embed-env (0.22.2).

## Układ w wydaniu

```
vectors/manifest.json, vectors/000000000.npz …        stary układ (nadal czytany)
vectors/<przestrzeń>/manifest.json                     indeks przestrzeni, zapisywany na końcu
vectors/<przestrzeń>/g-<generacja>/NNN.npz, keys.npy   dane; po adopcji bloki to ../NNN.npz
vectors/<przestrzeń>/journal.bin                       dziennik nowych wektorów (tylko dopisywany)
```

`<przestrzeń>` to `model--rewizja[:12]--format`, np. `sdadas--mmlw-e5-small--2c03d4d83448--cls-v1-416-32`. Bloki obejmują po 4096 rowid jak dotąd (`row`, `offset`, `v` float16). Kolejność w bloku jest taka jak w starym budowniczym (po długości sekwencji, stabilnie). `keys.npy` (n×16 uint8) idzie w kolejności bloków. Manifest zawiera pola starego (`model`, `revision`, `format`, `block`, `dim`, `weights`, `tokenizer`, `units`, `titles`), a do tego `space` (SHA-256 tożsamości), `identity`, `generation`, `chunks`, listę bloków z rozmiarem i SHA-256 oraz plik kluczy. Generacja to skrót z przestrzeni, sum units/acts oraz wierszy, offsetów i kluczy. Ta sama treść daje tę samą generację i bajtowo te same pliki: npz ma stałe znaczniki czasu.

`tools/retrieval.py` wybiera indeks według folderu `--model`. Bierze `vectors/<przestrzeń modelu>/`, a gdy go brak, stary `vectors/`. Sprawdza tożsamość (`require_compatible`), istnienie i rozmiar każdego pliku z manifestu, liczbę fragmentów i pokrycie rowid. Brak manifestu albo niezgodność kończy się błędem. Model inny niż MMLW opisuje plik `lexscope-model.json` w swoim folderze, w schemacie [tools/model_manifest.json](tools/model_manifest.json). Bez tego pliku obowiązuje przypięty manifest MMLW, czyli domyślnym modelem pozostaje MMLW. `verify_model --release` czyta ten sam indeks i dodatkowo liczy SHA-256 wszystkich jego plików.

## Polecenia

```sh
R=data/releases/2026-12-15; M=data/models/mmlw; P=.venv/bin/python
$P -m tools.vecstore adopt "$R" --model "$M"          # klucze dla starego indeksu, bez liczenia wektorów (ok. 40 s)
$P -m tools.vecstore plan NOWE --reuse "$R"           # ile fragmentów trzeba policzyć (tylko odczyt)
HF_HUB_OFFLINE=1 data/embed-env/bin/python -m tools.vectors NOWE --device cuda --reuse "$R"
$P -m tools.vecstore check NOWE                       # SHA-256 plików indeksu
$P -m tools.verify_model "$M" --release NOWE
```

Źródła gotowych wektorów: zatwierdzony indeks tej samej przestrzeni w wydaniu docelowym, każde `--reuse` oraz dziennik. Przy wczytaniu źródła sprawdzane są sumy SHA-256 wszystkich jego plików. Źródło nigdy nie jest zapisywane.

## Odporność na przerwanie

1. Brakujące klucze są sortowane deterministycznie (długość, klucz) i dzielone na partie. Każda partia trafia do `journal.bin` jako rekord: nagłówek, klucze, wektory i SHA-256 treści, potem `fsync`. Plik zaczyna się sumą przestrzeni, więc dziennik innego modelu jest odrzucany.
2. Przy starcie dziennik jest czytany do pierwszego niepełnego lub niezgodnego rekordu, a resztę obcina się. Partie z dziennika nie są liczone ponownie.
3. Bloki i `keys.npy` powstają w `g-<generacja>/` (plik tymczasowy, `fsync`, `rename`). Manifest powstaje na końcu: `manifest.json.tmp`, `fsync`, atomowy `rename`, `fsync` katalogu. Do tej chwili obowiązuje poprzedni manifest z poprzednimi plikami, bo żaden plik poprzedniej generacji nie jest nadpisywany.
4. Dwie budowy tej samej przestrzeni wykluczają się blokadą `flock` na `.lock`.
5. Budowa bez zmian kończy się bez liczenia i bez zapisu („up to date”).

Testy (fałszywy, deterministyczny enkoder, bez GPU) zabijają podproces SIGKILL po partii, w połowie zapisu rekordu dziennika, po bloku, przed manifestem i po pliku tymczasowym manifestu. Za każdym razem stary indeks pozostaje zatwierdzony i nienaruszony. Wznowienie nie liczy partii z dziennika, a wynik jest identyczny z budową bez przerwy.

## Bez mieszania przestrzeni modeli

Rozdzielenie działa na czterech poziomach. Tożsamość (model, rewizja, wagi, format, prefiks) wchodzi do każdego klucza. Każda przestrzeń ma własny katalog. Manifest zapisuje `space` i retrieval odrzuca katalog o innej sumie, np. przy tej samej rewizji i innych wagach. Dziennik ma nagłówek przestrzeni. `--reuse` wskazujące wydanie bez tej przestrzeni kończy się błędem „vectors of different models are never mixed”. Testy budują dwa fałszywe modele obok siebie w jednym wydaniu: klucze są rozłączne, wzajemne użycie jest odrzucane, a stary indeks innego modelu nie przechodzi `check_identity`.

Ograniczenie: `FORMATS` zna dziś tylko `cls-v1-416-32`, a `tools/vectors.Encoder` tylko MMLW (pooling CLS). Drugi model wymaga nowego formatu (np. pooling po ostatnim tokenie i jego tokenizer) i enkodera. Klucze, katalogi, dziennik i wybór przy zapytaniu są już na to gotowe.

## Stan danych (15 grudnia 2026)

- Aktywne wydanie: `adopt` dodał tylko `vectors/sdadas--mmlw-e5-small--2c03d4d83448--cls-v1-416-32/` (manifest i keys.npy, 7,4 MB). Bloki to dotychczasowe `../NNN.npz`, a stary `vectors/manifest.json` i 63 pliki npz są bajtowo bez zmian. Podział odtworzył wszystkie 63 bloki (wiersze, offsety, kolejność). Przed i po: `tools.evaluate --set control` daje te same liczby we wszystkich trybach, a top-100 semantyczne i top-10 hybrydowe dla 244 pytań kontrolnych są identyczne (ten sam JSON). `verify_model` przechodzi.
- Kandydat units-v2 w `data/candidates/c03` (units.sqlite z b04, kopia acts.sqlite, nowy lookup.sqlite). 455 980 fragmentów. 422 699 wzięto z aktywnego indeksu, wszystkie bajtowo równe zapisanym. Policzono 33 281 fragmentów (33 226 kluczy). GPU (RTX 5090, bf16, partia 64): 9,6 s liczenia, ok. 56 s całości z wczytaniem modelu, hashowaniem i podziałem. Proces zajął ok. 1,3 GB VRAM ponad tło (szczyt całej karty 2,4 GB). Próba 200 nowych fragmentów policzonych ponownie przez ONNX na CPU: kosinus min 0,99997, średnio 0,99998.
- Ta sama budowa przerwana `kill -9` po 12 928 kluczach w dzienniku. Wznowienie policzyło tylko 20 298 pozostałych. Wynik (manifest i 61 plików) jest bajtowo równy budowie bez przerwy w `data/candidates/c03/ref`. Ponowna budowa bez zmian: 0 wektorów, bez zapisu, ok. 45 s (hashowanie i podział).

## Plan benchmarku Qwen3-Embedding 0.6B i 8B (przed budową indeksów)

Indeksów Qwen nie budujemy, dopóki benchmark ich nie uzasadni. Modeli nie pobrano. Szacunki poniżej są rachunkowe, nie zmierzone.

| | MMLW small (dziś) | Qwen3-Embedding-0.6B | Qwen3-Embedding-8B |
|---|---|---|---|
| wymiar | 384 | 1024 (MRL do 32) | 4096 (MRL do 32) |
| dysk, 459 856 × float16 | 353 MB | ok. 0,94 GB | ok. 3,8 GB |
| RAM przy zapytaniu (float32 jak dziś) | ok. 0,7 GB | ok. 1,9 GB | ok. 7,5 GB |
| budowa na RTX 5090 | 133 s | ok. 0,5–1 h | ok. 8–12 h |
| VRAM przy budowie (bf16) | ok. 1,3 GB | poniżej 8 GB | ok. 16 GB wag i aktywacje, partia 8–16 |
| zapytanie na CPU | ONNX, ok. 40 ms | ONNX możliwy, do zmierzenia | wagi 16–32 GB, praktycznie nie na CPU |

Czas budowy liczony z ok. 2·10⁸ tokenów (459 856 okien po ok. 450 tokenów) i 2·parametry FLOP na token przy ok. 40% z ok. 200 TFLOPS bf16. Tokenizer Qwen dzieli polski tekst inaczej, więc liczba okien się zmieni.

1. **Podzbiór zamiast pełnego indeksu.** Jednostki będące celami w `tools/eval_control.jsonl`, top 100 z trybu hybrydowego MMLW dla każdego pytania (trudne negatywy) i 20 000 losowych jednostek, razem ok. 30–50 tys. fragmentów. MMLW na tym samym podzbiorze to punkt odniesienia. Każdy model dostaje własną przestrzeń (`lexscope-model.json`, nowy format z poolingiem po ostatnim tokenie, instrukcja tylko dla zapytań).
2. **Miary**, w części `tune`, z `held_out` dopiero raz na końcu (EVAL.md): ścisłe i łagodne top1, top10 i MRR trybów semantic i hybrid, AUC pytań bez odpowiedzi, mediana i p95 opóźnienia zapytania na CPU, RSS, zimny start, przepustowość budowy (fragmenty/s), szczyt VRAM, rozmiar na dysku. Dla 8B także wariant MRL 1024.
3. **Kryteria.** Pełny indeks 0.6B, gdy hybrid na `held_out` poprawia ścisłe MRR o co najmniej 0,03 i top10 o co najmniej 5 celów względem MMLW, a mediana zapytania na CPU nie przekracza 150 ms i RSS 4 GB. 8B tylko wtedy, gdy wyraźnie wyprzedza 0.6B (MRR +0,03) i istnieje akceptowalna ścieżka zapytania. Bez GPU przy zapytaniu 8B nadaje się najwyżej do offline’owego rerankingu. W przeciwnym razie zostaje MMLW.
4. Pobranie modeli wymaga zgody użytkownika (AGENTS.md). Pełny indeks 8B to wielogodzinne zadanie GPU, uruchamiane osobno.
