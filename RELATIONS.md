# Powiązania aktów według ELI

Po zbudowaniu wydania z katalogiem cache/eli i bazą acts.sqlite wykonaj lokalnie

```sh
python3 -m tools.relations data/releases/2026-12-15
```

Skrypt tworzy relations.sqlite w tym samym wydaniu i zastępuje poprzedni plik po kontroli integralności. Nie pobiera danych. Przy zmianie metadanych lub źródeł tekstu przebuduj graf. Każde wydanie przechowuj osobno.

```python
from pathlib import Path
from tools.relations import related

db = Path("data/releases/2026-12-15/relations.sqlite")
print(related(db, "DU/2023/734", relation="Inf. o tekście jednolitym"))
```

Funkcja zwraca powiązania w obu kierunkach. Pole direction opisuje kierunek względem wyszukiwanego aktu. Filtr relation przyjmuje dokładną polską nazwę z ELI. Parametry limit od 1 do 100 i offset od 0 stronicują listę links. Zestawienie counts obejmuje wszystkie wyniki po filtrowaniu.

## Dane na 15 grudnia 2026 r.

W 14 618 plikach szczegółowych ELI odczytano 176 697 wpisów w 16 kategoriach. To skierowane wpisy źródłowe. Ta sama zależność może wystąpić z obu stron lub powtórzyć się w obrębie jednej listy. Nie należy traktować ich jako niezależnych powiązań ani kompletnego wykazu cytowań w treści prawa.

- nodes zawiera metadane roczników DU i dodatkowe cele znane tylko z identyfikatora. Brak tytułu nie przesądza o brakującym przepisie.
- coverage przypisuje aktowi skróty SHA-256 źródłowego PDF, tekstu i szczegółów ELI. Związek z rewizją dotyczy kopii w danym wydaniu. Brak podstaw, by przypisać wszystkie związki do tego samego historycznego brzmienia.
- edges zachowuje kolejność ordinal w obrębie relacji. art i event_date są wartościami przekazanymi przez ELI.

## Kontrola tekstów jednolitych

Spośród 3 022 aktów oznaczonych original_with_amendments 1 175 nie miało linku do obwieszczenia. Pozostałe 1 847 miały taki link. Poniższe sygnały rozdzielają kandydatów do weryfikacji.

| Powód kontroli | Akty |
| --- | ---: |
| Data zmiany z ELI późniejsza niż publikacja obwieszczenia | 368 |
| Data zmiany późniejsza niż data dokumentu, do dnia publikacji włącznie | 1 |
| Niepełne metadane dat obwieszczeń | 3 |
| Pozostałe, wymagające porównania treści i zakresu zmian | 1 475 |

### Wybór najnowszego obwieszczenia

Jedna funkcja tools/chronology.py select_notice wybiera obwieszczenie dla relations.sqlite (latest_notice) i notices/links.json (tools/notices.py). Kolejność wpisów w ELI nie ma znaczenia. Klucz to rocznik i pozycja z identyfikatora DU/rok/pozycja, porównywane jako liczby. Dziennik Ustaw nadaje pozycje kolejno w chwili ogłoszenia, więc ten klucz jest porządkiem publikacji. Jest zawsze dostępny i nie daje remisów, także dla kilku obwieszczeń z jednego roku lub dnia. Identyfikatory w innej postaci są niżej i porównywane tekstowo.

Data ogłoszenia z ELI nie zmienia wyboru. Służy do kontroli. Obwieszczenie bez daty z nowszą pozycją wygrywa ze starszym datowanym, bo brak daty zwykle oznacza nieodświeżoną listę roczną, a nie starszy akt. Rozbieżności trafiają do coverage.notice_selection (w notices.sqlite: selection):

| Flaga | Znaczenie |
| --- | --- |
| undated_selection | wybrane obwieszczenie nie ma poprawnej daty ogłoszenia |
| date_order_conflict | inne obwieszczenie ma późniejszą datę ogłoszenia niż wybrane |
| year_mismatch | rok daty ogłoszenia różni się od rocznika w identyfikatorze |
| malformed_date | data w ELI nie ma postaci RRRR-MM-DD, traktowana jako nieznana |
| unparsed_id | identyfikator spoza postaci DU/rok/pozycja |

date_order_conflict, year_mismatch i unparsed_id ustawiają warning notice_order_conflict, nadrzędny wobec pozostałych ostrzeżeń. W wydaniu z 15 grudnia 2026 r. nie wystąpił żaden konflikt. undated_selection ma 6 aktów, w tym 3 oznaczone original_with_amendments. Dla DU/2023/734 pierwsza pozycja w ELI to DU/2026/114, lecz wybrane jest DU/2026/1043. DU/2023/920 wskazuje DU/2026/1677, którego brakuje na pobranej liście rocznej.

### Cztery rodzaje dat

Daty obwieszczenia są przechowywane osobno i nigdy nie zastępują się wzajemnie. Brak pozostaje NULL.

| Rodzaj | relations.sqlite coverage | notices.sqlite | Źródło |
| --- | --- | --- | --- |
| ogłoszenie w Dz.U. | notice_published | published | ELI promulgation z listy rocznej |
| wydanie (podpisanie, „z dnia”) | notice_signed | signed | ELI announcementDate z listy rocznej |
| wejście w życie | notice_in_force | in_force | ELI entryIntoForce, tylko z lokalnego rekordu szczegółowego obwieszczenia |
| pobranie PDF | brak | fetched, fetched_basis | notices/fetched.json (recorded) albo czas modyfikacji pliku (file_mtime) |

Lista roczna ELI nie zawiera entryIntoForce, a rekordy szczegółowe obwieszczeń nie są pobierane. Dlatego in_force jest w tym wydaniu nieznane dla wszystkich obwieszczeń. tools/notices.py zapisuje czas pobrania do notices/fetched.json od tej wersji. Wcześniejsze pliki mają tylko file_mtime. To słabsza podstawa, bo kopia lub dowiązanie może przenieść czas innego pobrania. Tabela nodes przechowuje surowe wartości ELI w kolumnach published i signed. Zestawienie znanych i nieznanych dat dla odrębnych obwieszczeń zwraca coverage w polu notices.dates. Wynik budowy relations podaje notice_dates i selection.

Żadna z tych dat nie wyznacza automatycznie stanu prawnego załącznika. Tekst jednolity może zawierać zmiany z odroczonym wejściem w życie. Należy sprawdzić treść obwieszczenia, załącznik, pominięte przepisy i późniejsze zmiany. Nawet przy warning równym NULL skrypt nie potwierdza aktualności.

Porównanie wykazu zmian z obwieszczenia z aktami zmieniającymi w ELI wykonuje tools/versions.py. Opis kategorii i ograniczeń zawiera VERSIONS.md.

Odesłania między konkretnymi jednostkami, czyli metadane „Podstawa prawna z art.” i cytaty z treści, buduje tools/references.py. Opis zawiera REFERENCES.md.
