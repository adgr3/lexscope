# Model wyszukiwania semantycznego

Lexscope używa modelu `sdadas/mmlw-e5-small` (BERT, 384 wymiary, pooling CLS, wektory znormalizowane). Zapytania liczy na CPU przez ONNX. GPU służy tylko do budowy wektorów wydania. Wzorzec plików i parametrów jest w [tools/model_manifest.json](tools/model_manifest.json), a sprawdza go `tools/verify_model.py`.

Rewizja modelu jest przypięta w `tools/vectors.py` (`REVISION`): `2c03d4d83448f7c780ff13883eea63abfb897055`. Manifest musi ją powtarzać, co sprawdza `verify_model` i test.

## Profile instalacji

| Profil | Polecenie | Model | Sieć po instalacji |
|---|---|---|---|
| Basic | `uv sync --locked` | niepotrzebny | niepotrzebna |
| Lokalny (wyszukiwanie hybrydowe) | `uv sync --locked --extra audit --extra semantic` | `data/models/mmlw` z `tokenizer.json` i `encoder.onnx` | niepotrzebna |
| Budowa wektorów i eksport ONNX (GPU) | osobne środowisko, lista poniżej | wszystkie pliki z manifestu | tylko do pobrania modelu |

Basic działa na przykładowej Konstytucji bez modelu, bez numpy, onnxruntime i tokenizers. Wydanie bez `--model` szuka tylko tekstowo. Żądanie `--mode semantic` bez modelu, albo `--model` bez extra `semantic`, kończy się komunikatem `error: ...` bez śladu stosu.

Zależności GPU nie należą do `pyproject.toml` i `uv.lock`. Dodanie grupy z torch do lockfile wymaga rozwiązania zależności online (`uv lock --offline` kończy się błędem), a plain `uv sync` nie powinien ściągać torcha do zwykłego `.venv`. Dlatego budowa ma własne środowisko (`data/embed-env`, poza gitem). Wersje z maszyny referencyjnej (Python 3.12), z których powstał `encoder.onnx` i wektory wydania 2026-12-15:

```
torch 2.10.0, transformers 4.57.6, onnx 1.23.2, onnxruntime 1.32.0,
tokenizers 0.22.2, safetensors 0.8.0, numpy 2.5.5 (+ morfeusz2 1.99.16)
```

Środowisko GPU, kopiowalnie (wymaga sieci do pobrania pakietów):

```sh
uv venv --python 3.12 data/embed-env
uv pip install --python data/embed-env/bin/python \
  torch==2.10.0 transformers==4.57.6 onnx==1.23.2 onnxruntime==1.32.0 \
  tokenizers==0.22.2 safetensors==0.8.0 numpy==2.5.5
```

## Instalacja modelu przez setup (S08)

Model jest opcjonalny. Podstawowa instalacja, profil basic i tryb `--offline` nigdy go nie
pobierają. Wyszukiwanie tekstowe (FTS5) działa bez niego. LexScope nie rozpowszechnia wag ani
eksportu ONNX ([tools/model_fetch.py](tools/model_fetch.py)).

```sh
# plan: źródło (Hugging Face, sdadas/mmlw-e5-small @ 2c03d4d…), licencja, transfer, miejsce
lexscope setup --dry-run --profile extended --embeddings on --model-download --target DIR
# pobranie od producenta po jawnej zgodzie, potem eksport ONNX w środowisku z torch
lexscope setup --profile extended --embeddings on --model-download \
  [--model-python data/embed-env/bin/python] --target DIR --package-dir PACZKI
# bez sieci: istniejący lokalny katalog modelu jest weryfikowany, nic nie jest pobierane
lexscope setup --profile extended --embeddings on --model-dir KATALOG --offline ...
```

- **Plan przed działaniem.** Komponent `model` ma `source.status: "producer_download"`,
  `url` drzewa przypiętej rewizji, listę plików z rozmiarem i SHA-256, licencję z
  `tools/model_manifest.json`, `sizes.transfer` (pliki upstream, ok. 488 MB) i
  `sizes.peak_update` (pliki upstream z eksportem `encoder.onnx`, ok. 958 MB). Tekstowy plan
  wypisuje to w linii `Model (opcjonalny): …`. Kreator pyta osobno `Pobrać model od
  producenta? [t/N]` (domyślnie nie) tylko przy `--embeddings on`, poza basic i offline.
- **Pobranie** (`--model-download`) idzie po pakietach. Adresy mają postać
  `https://huggingface.co/sdadas/mmlw-e5-small/resolve/<pełny commit>/<plik>`. Rewizja
  manifestu musi być pełnym hashem równym `REVISION` z `tools/vectors.py`, a nagłówek
  `X-Repo-Commit` odpowiedzi (także przekierowania) nie może wskazywać innej rewizji.
  Przekierowania tylko do hostów Hugging Face (`*.hf.co`, `*.huggingface.co`), najwyżej 5.
  Każdy plik trafia do `<target>/models/.mmlw-download/<plik>.part`. Wznowienie używa
  `Range`. Plik dłuższy niż w manifeście albo z inną sumą SHA-256 jest usuwany i odrzucany.
- **Eksport ONNX** to `python -m tools.convert_model <katalog>` w interpreterze z torch,
  transformers i onnx: `--model-python`, bieżący (gdy ma te moduły) albo `data/embed-env`.
  Działa offline (`HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`) i na CPU
  (`CUDA_VISIBLE_DEVICES=` pusty). GPU nie jest potrzebne. Bez takiego interpretera krok ma
  stan `manual` z gotowym poleceniem, a pobrane i sprawdzone pliki zostają w katalogu
  tymczasowym.
- **`--model-dir KATALOG`** niczego nie pobiera. Sprawdza `tokenizer.json` (SHA-256),
  obecne pliki upstream, obecność `encoder.onnx` i rewizję zapisaną obok modelu. Pliki
  runtime dowiązuje albo kopiuje do `<target>/models/mmlw`. Katalogu źródłowego nie zmienia.
  Gdy brak `encoder.onnx`, eksport działa na kopii.
- **Kontrola przed włączeniem.** Z extra `semantic` sprawdzane są identyfikatory tokenów
  zdania próbnego oraz wejścia, wyjście, wymiar, norma i wektor próbny ONNX. Dopiero wtedy
  katalog tymczasowy staje się `<target>/models/mmlw`. Poprzedni katalog zostaje jako
  `models/.mmlw.previous-<czas>`. Obok modelu powstaje `lexscope-model-source.json`
  z rewizją, źródłem i sumami. Wagi `model.safetensors` zostają lokalnie do
  `verify_model --full`. Do zapytań wystarczą `encoder.onnx` i `tokenizer.json`.
- **Wektory a tekst.** Po instalacji `execution.embeddings_check` porównuje wektory
  aktywnego wydania z manifestem modelu: model, rewizję, wagi, tokenizer, format, wymiar,
  SHA-256 bloków i kluczy, kształt kluczy oraz związanie z `units.sqlite` i `acts.sqlite`.
  Z modelem dochodzi `tools.embeddings.compatibility`. Bez modelu sprawdzana jest sama
  przestrzeń z manifestu.
- **Brak modelu.** Bez `--model-download` i `--model-dir`, także przy `--offline`, krok
  `install_model` ma stan `skipped`. Pojawia się ostrzeżenie `model_not_installed` ze
  źródłem, licencją, transferem i miejscem w JSON i na stderr (`UWAGA […]`). Kod wyjścia to 0.
  Wyszukiwanie `find` bez modelu działa tekstowo. Tryb `hybrid` dodaje pole `fallback`
  i notatkę na stderr. `--mode semantic` kończy się błędem `error: Semantic index not
  enabled: …` ze wskazówką instalacji. Kody wyjścia opisuje [SETUP.md](SETUP.md#kody-zakończenia).

Testy: `test_model_setup.py` używa atrapy producenta na `127.0.0.1` z małymi plikami
i fałszywym manifestem. Sprawdza plan, brak sieci w basic i offline, przerwany transfer
i wznowienie przez `Range`, Ctrl+C (kod 6) i dokończenie, inną rewizję (manifest, `main`,
nagłówek serwera), złą sumę, przekierowanie na obcy host i brak środowiska eksportu.
Sprawdza też katalog lokalny dobry i uszkodzony, CPU bez GPU, wyszukiwanie po odłączeniu
sieci i niezgodną przestrzeń wektorów. Test z prawdziwym modelem (`LEXSCOPE_MODEL=data/models/mmlw`)
tylko czyta katalog. Prawdziwe pobranie z Hugging Face **nie było uruchamiane**. Pliki
z lokalnej kopii podane przez lokalny serwer HTTP przeszły pełną ścieżkę z eksportem
w `data/embed-env` (S08, STATUS.md).

### Test właściciela na Windows (do wykonania przez Mateusza)

Rzeczywiste pobranie od producenta wykonuje właściciel na Windows VM po udostępnieniu
bety. W tej sesji niczego nie pobierano. W czystym katalogu, z siecią:

```powershell
$env:PYTHONUTF8 = "1"
uv sync --locked --extra semantic        # potem zawsze .venv\Scripts\python.exe: zwykłe `uv run` usuwa extras
.venv\Scripts\python.exe lexscope.py setup --dry-run --target data --profile manual --component acts --component findings --component model --embeddings on --model-download --package-dir PACZKI --dev --dev-trust-key KLUCZ --non-interactive
.venv\Scripts\python.exe lexscope.py setup --target data --profile manual --component acts --component findings --component model --embeddings on --model-download --package-dir PACZKI --dev --dev-trust-key KLUCZ --non-interactive --json > setup.json
# przerwij Ctrl+C w trakcie pobierania model.safetensors, potem powtórz to samo polecenie
.venv\Scripts\python.exe -m tools.verify_model data\models\mmlw --full
# odłącz sieć (karta VM), potem:
.venv\Scripts\python.exe lexscope.py --embeddings auto find "zwrot towaru kupionego w internecie"
```

Oczekiwane: plan pokazuje źródło, rewizję 2c03d4d…, licencję, transfer ok. 488 MB i
miejsce ok. 958 MB. Po Ctrl+C kod 6, w `models\.mmlw-download` zostaje `*.part`. Powtórka
wznawia, a log ma `SHA-256 zgodne` dla każdego pliku. Bez środowiska z torch krok
`install_model` ma stan `manual` z poleceniem eksportu i kod 4. Po eksporcie
(`--model-python` ze środowiskiem z torch) kod 0 i `verify_model --full` przechodzi.
Wydania 0.1.0-beta.1 i 0.1.0-beta.2 nie mają paczki wektorów MMLW, więc `embeddings_check.state` to `skipped`
(„Aktywne wydanie nie ma wektorów”), a `find` offline zwraca wyszukiwanie tekstowe
z powodem na stderr (`This release has no vector index`). `"resolved": "hybrid"` pojawi się
dopiero z paczką `vectors` zgodną z aktami wydania. Profil `extended` kończy się kodem 4,
dopóki wydanie nie ma paczki `history`. Zapisz `setup.json`, stderr i czasy.

## 1. Pobranie modelu (wymaga sieci i zgody użytkownika)

Zgodnie z AGENTS.md nie pobieraj modeli bez wyraźnej prośby. Poniższy krok łączy się z Hugging Face. Pobierz dokładnie przypiętą rewizję, tylko te pliki:

```sh
data/embed-env/bin/python - <<'PY'
from huggingface_hub import snapshot_download
snapshot_download(
    "sdadas/mmlw-e5-small",
    revision="2c03d4d83448f7c780ff13883eea63abfb897055",
    local_dir="data/models/mmlw",
    allow_patterns=[
        "model.safetensors", "config.json", "tokenizer.json",
        "tokenizer_config.json", "special_tokens_map.json", "1_Pooling/config.json",
        "README.md",
    ],
)
PY
```

Pliki z `huggingface_hub` są zależnością środowiska GPU. Nazwy plików zgadzają się z kopią lokalną; nie sprawdzono offline, czy repozytorium upstream zawiera dokładnie te nazwy w tej rewizji.

## 2. Weryfikacja SHA-256 (bez sieci)

Sumy plików upstream zapisano w manifeście z lokalnej kopii użytej do zbudowania wydania. Suma `model.safetensors` i `tokenizer.json` jest też zapisana w `vectors/manifest.json` każdego wydania (`weights`, `tokenizer`). Nie potwierdzono ich offline względem Hugging Face: zgodność z rewizją opiera się na przypiętym hashu commita i na tych sumach.

```sh
.venv/bin/python -m tools.verify_model data/models/mmlw --full
```

Bez `--full` sprawdzane są tylko pliki potrzebne do zapytań (`encoder.onnx`, `tokenizer.json`).

## 3. Eksport ONNX (GPU nie jest potrzebne, wymaga środowiska z torch)

```sh
data/embed-env/bin/python -m tools.convert_model data/models/mmlw
```

Skrypt eksportuje encoder (opset 17, wejścia `input_ids`, `attention_mask`, wyjście `vector` już znormalizowane) i porównuje ONNX z torchem na trzech zapytaniach (`atol=1e-5`). `encoder.onnx` to plik wygenerowany lokalnie. Jego suma może zależeć od wersji torch i onnx, więc po własnym eksporcie uruchom:

```sh
.venv/bin/python -m tools.verify_model data/models/mmlw --re-exported --release data/releases/R
```

`--re-exported` pomija sumę `encoder.onnx`, ale sprawdza nazwy wejść i wyjść, wymiar 384, normalizację, wektor próbny zdania `query: Czy mogę zwrócić rzecz kupioną w internecie?` (tolerancja 1e-3) oraz zgodność z zapisanymi wektorami.

## 4. Pełna weryfikacja z wydaniem

```sh
.venv/bin/python -m tools.verify_model data/models/mmlw --release data/releases/2026-12-15 [--sample 24]
```

Sprawdza po kolei (status wyjścia 1 przy pierwszej niezgodności):

1. rewizja w `tools/vectors.py` = rewizja w manifeście,
2. obecność plików, rozmiary i SHA-256,
3. tokenizer: identyfikatory zdania próbnego i tokenów specjalnych (`<s>`=0, `<pad>`=1, `</s>`=2),
4. ONNX: wejścia, wyjście, wymiar, norma 1 i wektor próbny,
5. tożsamość `vectors/manifest.json` (model, rewizja, format, wymiar, suma wag i tokenizera),
6. wektory: ponowne policzenie próbki zapisanych fragmentów na CPU (ten sam podział `cls-v1-416-32`, ten sam prefiks `passage: `) i kosinus względem zapisanych. Próg to min 0,999 i średnia 0,9995. Na wydaniu 2026-12-15 (200 fragmentów) wyszło min 0,99997, średnia 0,99998. Różnica wynika z zapisu float16.

Polecenie tylko czyta wydanie i model.

## Tryby embeddingów (N06)

Domyślne wyszukiwanie to FTS5 bez modelu. Globalna opcja `--embeddings` przyjmuje te same
słowa co `setup --embeddings` ([tools/embeddings.py](tools/embeddings.py)):

```sh
.venv/bin/python lexscope.py --embeddings auto find "zwrot towaru kupionego w internecie"
.venv/bin/python lexscope.py --embeddings on --model data/models/mmlw find "..."   # jawny folder modelu
.venv/bin/python lexscope.py --embeddings off find "..."                           # tylko FTS5
```

| Tryb | Działanie |
|---|---|
| `off` | tylko FTS5, bez modelu, numpy i onnxruntime |
| `auto`, `on` | hybryda, gdy model przechodzi kontrolę zgodności, inaczej FTS5 i powód na stderr oraz w polu `embeddings` wyniku `find` |
| `--model KATALOG` | jawny lokalny model. Bez `--embeddings` zachowuje dotychczasowe zachowanie: niezgodność to błąd |

Bez `--model` kandydaci to `<wydanie>/model` (paczka modelu, PACKAGES.md), a potem
`<katalog danych>/models/mmlw`. Przed włączeniem hybrydy sprawdzane są: pliki runtime,
indeks wektorów przestrzeni modelu, model, rewizja, wagi, format, wymiar, suma
`tokenizer.json`, identyfikatory tokenów zdania próbnego (gdy manifest ma `probe`) oraz
związanie wektorów z `units.sqlite` i `acts.sqlite`. Model, który przejdzie kontrolę, ale
nie wczyta się (np. uszkodzony `encoder.onnx`), też kończy się powrotem do FTS5 z powodem.
Wektory różnych przestrzeni nigdy nie są mieszane. Zapytania liczy CPU. GPU (`--device gpu`
w `setup`) dotyczy tylko budowy wektorów w osobnym środowisku. Lexscope nie korzysta
z OpenAI, OpenRouter ani innych płatnych lub zdalnych usług embeddingów. Testy
(test_packages.py) używają małego tokenizera słownikowego i zastępczej sesji ONNX, bez
prawdziwego modelu.

## Zabezpieczenie przy wyszukiwaniu

Indeks wektorów, klucze fragmentów, budowa przyrostowa i układ `vectors/<przestrzeń modelu>/` są opisane w [VECTORS.md](VECTORS.md). Retrieval i `verify_model` czytają najpierw indeks przestrzeni modelu, a dopiero potem stary `vectors/manifest.json`.

`tools/retrieval.py` przy otwarciu wektorów porównuje `vectors/manifest.json` z manifestem modelu (model, rewizja, format, wymiar, sumy wag i tokenizera), sprawdza obecność i rozmiar `tokenizer.json` (oraz jego sumę, jak dotychczas), obecność `encoder.onnx` i zgodność wymiaru wyjścia z indeksem. Niezgodność przerywa start z błędem, żeby nie mieszać przestrzeni wektorów różnych modeli. Nie liczy sumy `encoder.onnx` ani wag (kosztowne), więc pełną kontrolę daje `verify_model`.

## Licencja

Karta modelu deklaruje `license: apache-2.0` w przypiętej rewizji 2c03d4d (lokalna kopia i Hugging Face, odczyt 16.12.2026). W repozytorium modelu nie ma pliku LICENSE ani NOTICE. Model bazowy wg `config.json` to `intfloat/multilingual-e5-small`, którego karta deklaruje `license: mit`, także bez pliku z informacją o prawach. Warunki danych treningowych (destylacja na parach polsko-angielskich) nie są znane. Decyzja P05: LexScope nie rozpowszechnia wag ani eksportu ONNX. Użytkownik pobiera model u źródła poleceniami wyżej, a bez modelu działa FTS5. Paczka `model` służy tylko do przeniesienia własnej kopii (`licence_status: local_only`, w `LICENSES/` tekst Apache-2.0). Repozytorium Lexscope nie zawiera modelu (`data/` jest poza gitem). Szczegóły: [SOURCES.md](SOURCES.md).

## Praca bez sieci

Zapytania nie używają sieci ani torcha. Test `test_model.py` uruchamia wyszukiwanie hybrydowe z zablokowanymi gniazdami i `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`. Testy na prawdziwym modelu są opt-in:

```sh
LEXSCOPE_RELEASE=data/releases/2026-12-15 LEXSCOPE_MODEL=data/models/mmlw \
  .venv/bin/python -m unittest -v test_model
```

## Qwen3 Embedding (gotowy indeks, B04 i B05)

Wydanie 0.1.0-beta.2 ma jeden opcjonalny indeks: **qwen-small** dla
`qwen3-embedding:0.6b` (Ollama, Q8_0, 1024 wymiary, 693 414 fragmentów). Indeks liczy
autor na GPU. U użytkownika nie powstaje żaden wektor korpusu. Liczony jest tylko wektor
zapytania przez lokalne Ollama.

Jedna opcja dla agenta i kreatora, także po instalacji. Wymaga numpy w `.venv`: bootstrap
z `--semantic` (PowerShell `-Semantic`) dodaje lekki extra `qwen`. Bez numpy plan oznacza
krok jako niedostępny (`semantic_unavailable`) z tą wskazówką i niczego nie pobiera.
Ollamę użytkownik instaluje z oficjalnego instalatora ollama.com, po zgodzie. Gotowe
polecenia PowerShell i POSIX: agents/install.md, aneks, krok K.

```sh
P=.venv/bin/python   # środowisko z extra qwen (numpy): bootstrap --semantic (PowerShell -Semantic)
$P lexscope.py setup --target T --semantic small --release-tag TAG --release-download [--ollama-pull] --dev --dev-trust-key KLUCZ --json
$P lexscope.py setup --target T --semantic small --package-dir KATALOG_WYDANIA ...   # bez sieci
$P lexscope.py setup --target T --semantic none     # wyłączenie, pliki zostają
$P lexscope.py setup --target T --semantic small    # ponowne włączenie bez pobierania
```

- Bez `--profile` na istniejącej instalacji setup zachowuje zainstalowane komponenty
  i zajmuje się tylko indeksem. Profil basic nigdy sam nie wybiera indeksu.
- Wybór trafia do `<target>/lexscope-config.json`. `find`, `web` i `mcp` uruchomione na
  wydaniu tej instalacji (także przez wpis z `mcp-config`) czytają go same. Nie trzeba
  podawać ścieżek, digestów ani nazwy modelu. Kolejne `setup` bez `--semantic` zachowują
  wybór (`plan.semantic.selected_by: config`) i przy aktualizacji pobierają pasujący indeks.
- Model sprawdzany jest dopiero po wyborze, w lokalnym Ollama: `OLLAMA_HOST` (domyślnie
  127.0.0.1:11434), tylko adres pętli zwrotnej, inny adres jest odrzucany. Model musi mieć
  dokładnie digest z manifestu indeksu (`index.json`, manifest wydania). Brakujący model
  pobiera wyłącznie `--ollama-pull` przez API lokalnego Ollama od dostawcy. Po pobraniu
  digest jest sprawdzany ponownie: przesunięty tag oznacza odmowę. Model o tej samej nazwie
  i innym digeście nigdy nie jest nadpisywany ani zastępowany. LexScope nie uruchamia,
  nie konfiguruje i nie otwiera portu Ollama.
- Brak modelu, serwera, plików albo niezgodny indeks: tryb `hybrid` działa na tekście
  (FTS5 z odmianą, `mode: inflected`) z powodem w polu `fallback`, `semantic` kończy się
  czytelnym błędem. Start CLI i MCP czyta tylko pliki. Pierwsze zapytanie wykonuje jedno
  `/api/tags` (potem co 5 minut i po błędzie) i każde zapytanie jedno `/api/embed` (test).
- Wyszukiwanie mapuje `vectors.f16` z dysku i liczy blokami po 64 MB, więc pamięć
  procesu pozostaje ograniczona. Pełne skanowanie małego indeksu czyta 1,4 GB na zapytanie
  (z pamięci podręcznej systemu, gdy RAM wystarcza).

Format i dystrybucja: [tools/qwen_blocks.py](tools/qwen_blocks.py) (`lexscope-qwen-blocks-1`),
[tools/semantic.py](tools/semantic.py) i PACKAGES.md (części do 1 GiB). Licencja:
[licenses/semantic.md](licenses/semantic.md).

### Budowa indeksu (autor wydania)

Wymaga lokalnego Ollama albo serwera llama.cpp z tym samym plikiem GGUF i środowiska
z extra semantic.

```sh
python -m tools.qwen --release RELEASE --model qwen3-embedding:0.6b --out small.sqlite   # wznawiane
python -m tools.qwen_blocks export small.sqlite --release RELEASE --out blocks/qwen-small --gguf-sha S --quant Q8_0
python -m tools.semantic parts blocks/qwen-small --release RELEASE --version V --out KATALOG_WYDANIA
```

Stary sposób z plikiem SQLite nadal działa: `lexscope.py --release RELEASE --qwen-index
PLIK.sqlite find … --mode semantic`. `--qwen-index` przyjmuje też katalog bloków. Próba
na jednym akcie: `--eli DU/1997/483`. `tools.qwen` łączy się z `OLLAMA_HOST` (tylko pętla
zwrotna). Model i indeks zostają na komputerze użytkownika.
