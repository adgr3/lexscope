## Paczka aktów (acts): licencja i pochodzenie

**Zakres.** `acts.sqlite` (strony tekstu z FTS5), `units.sqlite` (jednostki redakcyjne),
`lookup.sqlite` (indeks wyszukiwania jednostek), opcjonalnie `relations.sqlite` (relacje ELI),
`references.sqlite` (odesłania między jednostkami) i `sync.json` (opis wydania). Liczby wierszy
i sumy plików są w `lexscope-package.json`.

**Źródło.** Kancelaria Sejmu: API ELI (https://api.sejm.gov.pl/eli, https://eli.gov.pl) oraz
PDF-y Dziennika Ustaw (tekst ogłoszony i ujednolicony), zastępczo dziennikustaw.gov.pl.
Data stanu: pole `scope.as_of` manifestu.

**Prawa.**
- Tekst ustaw, rozporządzeń i Konstytucji nie jest przedmiotem prawa autorskiego (art. 4 pkt 1
  ustawy z dnia 4 lutego 1994 r. o prawie autorskim i prawach pokrewnych, ELI DU/1994/83).
  Metadane ELI i obwieszczenia to urzędowe materiały (art. 4 pkt 2) i informacja sektora
  publicznego (art. 5 ustawy o otwartych danych, ELI DU/2021/1641). Strony API i ELI nie
  podają warunków ponownego wykorzystania (odczyt 16.12.2026); warunków w BIP nie sprawdzono.
- Teksty ujednolicone mają w stopce „©Kancelaria Sejmu”. Ta informacja została w tekście.
- Opracowanie LexScope (struktura bazy, podział na jednostki, flagi jakości, indeksy, relacje
  i odesłania, kompilacja w SQLite) jest udostępnione na CC BY 4.0 (`licence_status: cc_by_4_0`,
  opis niżej). Licencja nie obejmuje samego tekstu aktów. Licencja MIT kodu LexScope nie
  obejmuje tej paczki.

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

**Wymagane oznaczenia.** Przy cytowaniu tekstu aktu podaj źródło (Dziennik Ustaw, ELI) i datę
stanu. Zachowaj informację „©Kancelaria Sejmu” tam, gdzie występuje w tekście.

**Zmiany.** Tekst wydobyto z PDF bez normalizacji. Dokumenty bez warstwy tekstowej mogły przejść
OCR bez ręcznej weryfikacji (flaga `ocr_unverified`). Podział na jednostki jest automatyczny
(flaga `tentative`). Daty obowiązywania nie są ustalane. Wynik może zawierać błąd ekstrakcji,
brzmienie historyczne lub niepełny załącznik. Wiążący jest tekst w Dzienniku Ustaw.

**Dalsze udostępnianie.** Tekst aktów możesz udostępniać swobodnie. Pliki SQLite jako całość
możesz udostępniać na warunkach CC BY 4.0 z oznaczeniem jak wyżej, zachowując informację
o źródle aktów i „©Kancelaria Sejmu”. Prawa Kancelarii Sejmu jako producenta bazy ELI
nie są przedmiotem tej licencji (SOURCES.md).
Akty mogą zawierać dane osobowe z urzędowej publikacji; licencja nie rozstrzyga ich ochrony.
