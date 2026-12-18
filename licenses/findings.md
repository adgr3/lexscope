## Paczka znalezisk (findings): licencja i pochodzenie

**Zakres.** `findings.sqlite`: publiczny plik `lexscope-public-findings-1` zbudowany od zera
wyłącznie z rekordów z listy akceptacji (FINDINGS.md). Liczbę rekordów, wersję reguł i skrót
listy akceptacji podaje `compat.public_findings` w manifeście. Paczka nie zawiera orzeczeń,
cytatów z orzeczeń, sygnatur ani identyfikatorów portali sądowych.

**Źródło.** Opisy usterek legislacyjnych opracowane przez autora LexScope: część powstała we
wcześniejszym badaniu prawa metodą Lean tego samego autora (publiczny snapshot wyników
z 13 grudnia 2026 r., tam na CC BY 4.0), część to nowsze opracowania, w tym D10, D11
i opracowania pochodzenia sądowego (P03). Rewizja źródeł każdego rekordu jest w polu
`source_revision`. To informacja o pochodzeniu, nie dodatkowy wymóg oznaczenia: autor
obu projektów nie wymaga osobnego oznaczenia wcześniejszego repozytorium (decyzja z 16.12.2026).

**Prawa.**
- Opisy, porównania i redakcja rekordów to opracowanie autora LexScope, udostępnione na
  CC BY 4.0 (`licence_status: cc_by_4_0`, opis niżej).
- Teksty aktów cytowane w rekordach: art. 4 pkt 1 ustawy o prawie autorskim; licencja ich
  nie obejmuje.
- Licencja nie zastępuje przeglądu: każdy rekord trafia do paczki dopiero po zatwierdzeniu
  redakcyjnym i ocenie prywatności (prywatna lista akceptacji, FINDINGS.md). Licencja
  MIT kodu nie obejmuje tej paczki.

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

**Zmiany.** Każdy rekord przeredagowano względem wcześniejszych opracowań: wybrano pola
z zamkniętego zestawu, usunięto ścieżki, nazwy plików, historię importu i odwołania do
materiału sądowego, powiązano przepisy z jednostkami wydania aktów, dodano zastrzeżenia,
daty sprawdzenia i jedną etykietę „Wykryte przez AI”. Opracowania pochodzenia sądowego
napisano od nowa i zanonimizowano, bez danych sprawy; metoda odkrycia jest oznaczona ogólnie.
Znaleziska pochodzą z automatycznej analizy. Nie przeszły niezależnej weryfikacji
prawniczej. Mogą zawierać błędy lub pomijać istotny kontekst.

**Dalsze udostępnianie.** Na warunkach CC BY 4.0 z oznaczeniem jak wyżej i informacją, że
materiał zmieniono, jeśli go zmieniasz.

**Dane osobowe.** Licencja nie rozstrzyga kwestii danych osobowych. Ocena identyfikowalności
uwzględnia motyw 26 RODO i należy do przeglądu P03, nie do skanera.
