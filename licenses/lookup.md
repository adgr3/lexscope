## Paczka indeksu tekstowego (lookup): licencja i pochodzenie

**Zakres.** `lookup.sqlite`: indeks pełnotekstowy SQLite FTS5 jednostek aktów (tabele
`metadata`, `words` i `words_current`). Paczka jest związana z bajtami `units.sqlite`
i `acts.sqlite` z paczki aktów (`compat.requires.acts` w manifeście). Nie zawiera tekstu
jednostek, tylko indeks słów (`content=''`).

**Źródło.** Zbudowany raz przez `python -m tools.retrieval` z plików paczki aktów. Ten sam
plik powstaje lokalnie przy instalacji bez tej paczki.

**Prawa.**
- Tekst wejściowy: art. 4 pkt 1 ustawy o prawie autorskim (ELI DU/1994/83).
- Indeks to opracowanie LexScope, udostępnione na CC BY 4.0 (`licence_status: cc_by_4_0`,
  opis niżej). Licencja MIT kodu nie obejmuje tej paczki.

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

**Wymagane oznaczenia.** Oznaczenie CC BY 4.0 jak wyżej.

**Zmiany.** Litera ł zamieniona na l, znaki diakrytyczne usuwane przez tokenizer
(`unicode61 remove_diacritics 2`), poprawiony widok jednostek z błędnym kodowaniem fontu.

**Dalsze udostępnianie.** Na warunkach CC BY 4.0 z oznaczeniem jak wyżej. Indeks działa tylko
z tymi samymi `units.sqlite` i `acts.sqlite`.
