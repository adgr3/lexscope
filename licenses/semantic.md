## Indeks semantyczny Qwen (qwen-small): licencja i pochodzenie

**Zakres.** Katalog formatu `lexscope-qwen-blocks-1`: `vectors.f16` (wektory fragmentów
jednostek), `keys.i32` (jednostka i przesunięcie fragmentu) i `index.json` (model, digest
Ollama, przetwarzanie, sumy). Rozpowszechniany jako części do 1 GiB wymienione w podpisanym
manifeście wydania. Indeks jest związany z bajtami `units.sqlite` i z digestem modelu Ollama.
Nie zawiera wag modelu ani orzeczeń.

**Źródło.** Tekst jednostek z paczki aktów, przetworzony modelem qwen3-embedding (Ollama,
digest w `index.json`) przez `tools/qwen.py` i `tools/qwen_blocks.py`.

**Prawa.**
- Tekst wejściowy: art. 4 pkt 1 ustawy o prawie autorskim (ELI DU/1994/83).
- Model: Qwen3-Embedding, licencja Apache-2.0 według karty modelu. Licencja dotyczy modelu, nie
  wyników jego działania. Model pobiera użytkownik od dostawcy przez własne Ollama.
- Wektory to opracowanie LexScope, udostępnione na CC BY 4.0 (`licence_status: cc_by_4_0`,
  opis niżej). Licencja MIT kodu nie obejmuje tego indeksu.

<!-- project:cc-by -->
**Licencja opracowania: CC BY 4.0.** Mateusz Kardas udostępnia opracowanie LexScope zawarte w tej
paczce na licencji Creative Commons Uznanie autorstwa 4.0 Międzynarodowe (CC BY 4.0):
https://creativecommons.org/licenses/by/4.0/ (opis po polsku: https://creativecommons.org/licenses/by/4.0/deed.pl,
tekst prawny: https://creativecommons.org/licenses/by/4.0/legalcode).
Licencji udzielono w zakresie praw przysługujących autorowi; teksty aktów normatywnych nie są przedmiotem prawa autorskiego
(art. 4 ustawy z dnia 4 lutego 1994 r. o prawie autorskim i prawach pokrewnych). Decyzja
właściciela z 2026-12-16 (SOURCES.md).

- **Oznaczenie** (sekcja 3(a)(1)): „LexScope, Mateusz Kardas, https://github.com/mateuszkardas/lexscope, CC BY 4.0”. Adres materiału: https://github.com/mateuszkardas/lexscope.
- **Zmiany:** wskaż, czy i jak zmieniłeś materiał. Zmiany wprowadzone przez LexScope względem
  źródeł opisuje sekcja „Zmiany” tego pliku.
- **Bez dodatkowych ograniczeń** (sekcja 2(a)(5)(B)): nie nakładaj warunków prawnych ani
  środków technicznych, które ograniczają innym korzystanie z materiału na warunkach licencji.
- Licencja nie obejmuje tekstów aktów ani materiałów osób trzecich (model, zależności,
  materiał Lexifiny) i nie rozstrzyga kwestii danych osobowych. Brak gwarancji: sekcja 5.
<!-- /project:cc-by -->

**Wymagane oznaczenia.** Oznaczenie CC BY 4.0 jak wyżej. Przy publikacji wyników podaj model
i digest z `index.json`.

**Zmiany.** Teksty podzielono na okna 1200 znaków z krokiem 1050, z prefiksem ELI i etykiety,
zapisano znormalizowane wektory float16 (MODEL.md).

**Dalsze udostępnianie.** Na warunkach CC BY 4.0 z oznaczeniem jak wyżej. Wektory są użyteczne
tylko z tym samym modelem i tym samym `units.sqlite`.
