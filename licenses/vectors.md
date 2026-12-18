## Paczka wektorów (vectors): licencja i pochodzenie

**Zakres.** `vectors/<przestrzeń>/manifest.json`, `keys.npy` i bloki `*.npz`: embeddingi
fragmentów jednostek aktów. Paczka jest związana z bajtami `units.sqlite` i `acts.sqlite`
oraz z przestrzenią modelu (`compat.model_space` w manifeście). Nie zawiera wag modelu ani
orzeczeń.

**Źródło.** Tekst jednostek z paczki aktów, przetworzony modelem sdadas/mmlw-e5-small
(Hugging Face, rewizja w `compat.model_space.revision`) przez `tools/vectors.py`.

**Prawa.**
- Tekst wejściowy: art. 4 pkt 1 ustawy o prawie autorskim (ELI DU/1994/83).
- Model: karta sdadas/mmlw-e5-small deklaruje Apache-2.0, model bazowy
  intfloat/multilingual-e5-small deklaruje MIT (odczyt 16.12.2026). Obie licencje dotyczą
  modelu, nie wyników jego działania.
- Wektory to opracowanie LexScope, udostępnione na CC BY 4.0 (`licence_status: cc_by_4_0`,
  opis niżej). Wag modelu paczka nie zawiera; model zachowuje własną licencję i nie jest
  rozpowszechniany przez LexScope. Licencja MIT kodu nie obejmuje tej paczki.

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

**Wymagane oznaczenia.** Oznaczenie CC BY 4.0 jak wyżej. Przy publikacji wyników podaj też
model i rewizję: „MMLW-e5-small (sdadas/mmlw-e5-small), Apache-2.0”.

**Zmiany.** Teksty podzielono na fragmenty z prefiksem `passage: ` i zapisano wektory float
według formatu z `compat.model_space.format`.

**Dalsze udostępnianie.** Na warunkach CC BY 4.0 z oznaczeniem jak wyżej. Wektory są
użyteczne tylko z tym samym modelem; model pobiera użytkownik u źródła (MODEL.md).
