# Wstępny podział aktów na jednostki

Skrypt pracuje na wydaniu z plikami `texts/manifest.jsonl`, tekstami z tego manifestu oraz katalogiem `audit/acts/acts.jsonl`. Pierwszeństwo mają teksty ujednolicone U wybrane przy przygotowywaniu wydania. Nie jest potrzebne połączenie z siecią.

```sh
uv run --extra audit --extra semantic python -m tools.units data/releases/2026-12-15 data/candidates/NAZWA/units.sqlite
uv run --extra audit --extra semantic python -m unittest -v test_units
```

Bez drugiego argumentu wynik zastępuje `units.sqlite` w katalogu wydania, a od tego pliku zależą lookup.sqlite, identity.sqlite i wektory. Do prób wskazuj osobny plik. Kod tworzy podział `units-v2` opisany poniżej. Aktywne wydanie 2026-12-15 ma jeszcze `units-v1` bez tabeli `meta`. Budowa sprawdza sumę SHA-256 każdego wejścia i ponownie liczy ją po sklejeniu segmentów. Zakończenie kontroli SQLite poprzedza podmianę pliku.

## Odczyt

```python
from pathlib import Path
from tools.units import list_units, get_unit

db = Path("data/releases/2026-12-15/units.sqlite")
for item in list_units(db, "DU/2010/857", "Art. 38a"):
    print(item["page_start"], item["page_end"], item["flags"])
    print(get_unit(db, item["id"])["body"])
```

Lista zachowuje kolejność źródła i wszystkie wystąpienia etykiety. Parametr `label` jest opcjonalny i działa przez dokładne porównanie. Domyślne `limit=100`, maksymalnie 500, `offset=0`. Numer kolejny `seq` i strony PDF liczą się od 1. `revision` w units.sqlite to SHA-256 pliku PDF (nazwa historyczna). `id` to identyfikator fragmentu: wskazuje konkretne wystąpienie w danej wersji źródła i ekstrakcji. Trwałą tożsamość między wydaniami opisuje sekcja „Tożsamość jednostek i rewizje”.

## Zakres i kontrola jakości

W wydaniu z 15 grudnia 2026 jest 14 618 dokumentów. Parser wydzielił 135 614 nagłówków typu Art. i 103 882 typu §. W 81 dokumentach nie rozpoznał nagłówka i zachował całość jako „Bez podziału”. „Początek” zawiera wszystko przed pierwszym rozpoznanym nagłówkiem. W Konstytucji sprawdzono dokładny ciąg od art. 1 do 243. Dwa art. 38a ustawy o sporcie pozostały odrębnymi rekordami na stronach 32 oraz 32–33.

Każdy segment ma flagę `tentative`. Flagi jakości v2 (`quoted_headings`, `suspected_superscript`, `footnote_glued`, `other_position`, `font_mojibake` i inne) wyznacza tools/quality.py. Parser rozpoznaje nagłówki na początku wiersza lub strony, artykuły w ustawach i paragrafy w rozporządzeniach. Zachowuje przypisy, nagłówki stron, załączniki oraz inne treści do kolejnej granicy. `range` oznacza jeden nagłówek zakresowy. `editorial_marker` sygnalizuje nawias redakcyjny. `shared_pdf` informuje o identycznym pliku pod kilkoma identyfikatorami. Flagi OCR, brakujących dat oraz nowelizacji pozostają przy tekście.

Flaga `duplicate_label` obejmuje 16 094 segmenty. Powtórzenie może pochodzić z cytowanej nowelizacji, wyrażeń takich jak § 3.01., indeksów górnych spłaszczonych podczas ekstrakcji lub całego numeru Dziennika Ustaw w jednym pliku. Samo powtórzenie nie przesądza o błędzie legislacyjnym. Zgodność bajtów dotyczy tekstów po ekstrakcji. Brzmienie przepisu, grafiki, wynik OCR i daty obowiązywania wymagają odrębnej kontroli.

## Indeksy górne i przypisy

pdftotext i pdfium gubią położenie znaków, więc art. 21¹ stawał się art. 211. `tools/superscripts.py` rozpoznaje podniesione cyfry po rozmiarze i położeniu w PDF i zapisuje je jako znaki Unicode (`21¹`, znak przypisu `²⁾`). Podmiana jest znak za znak, więc pozycje i strony się nie zmieniają. Ten sam kod działa przy synchronizacji z ELI. Bazę wydania poprawiono narzędziem `tools/superscripts_base.py` (wpis `superscripts` w tabeli `meta`). Skany OCR nie mają takiej informacji i zostają bez zmian.

`tools.quality.layout` składa tekst do czytania: wycina stopki i nagłówki stron ze środka zdania, a rozpoznane przypisy zwraca osobno (`footnotes`). Zapisany tekst zostaje bez zmian (`raw`).

## Tożsamość jednostek i rewizje

`tools/identity.py` buduje `identity.sqlite` obok `units.sqlite`. Plik units.sqlite się nie zmienia, więc lookup.sqlite i wektory (powiązane z rowid i SHA-256 units.sqlite) pozostają ważne.

```sh
python -m tools.identity data/releases/2026-12-15                 # pierwsze wydanie, od zera
python -m tools.identity data/releases/NOWE --previous data/releases/2026-12-15
python -m unittest -v test_identity
```

Z --previous skrypt kopiuje całą historię z poprzedniego identity.sqlite, a teksty poprzedniej rewizji czyta z jego units.sqlite (tylko do oceny podobieństwa). Poprzednie wydanie jest tylko czytane. Wynik powstaje w pliku tymczasowym, po PRAGMA quick_check zastępuje poprzedni (stara kopia zostaje jako identity.sqlite.bak). Budowa pełnego wydania trwa około 10 s. Ten sam zestaw wejść daje bajtowo ten sam plik, niezależnie od kolejności aktów w manifeście i rowid w units.sqlite.

### Trzy identyfikatory

| Byt | Postać | Trwałość |
| --- | --- | --- |
| akt | ELI, np. `DU/2010/857` | Klucz naturalny nadawany przez Dziennik Ustaw. Nie zmienia się. Wszystkie 14 618 aktów wydania ma postać DU/rok/pozycja. Inną postać skrypt przyjmuje bez zmian i oznacza `acts.standard_eli=0` (licznik `acts_nonstandard_eli`). |
| jednostka | `unit_id`, np. `DU/2010/857:art-38a`, `DU/2010/857:art-38a:2` | ELI, uproszczona etykieta z chwili pierwszego nadania (`art-`, `par-`, `poczatek`, `bez-podzialu`, indeks górny `^3`) i numer wystąpienia tej etykiety w akcie, pomijany dla pierwszego. Nie zależy od PDF, SHA ani globalnej kolejności. Nadany raz, nigdy nie jest używany ponownie. |
| rewizja | `revision_id`, SHA-256 z (schemat, ELI, SHA-256 PDF, SHA-256 tekstu, wersja podziału `units-v1`) | Jedna wyekstrahowana wersja źródła aktu. Tabela revisions: plik źródłowy, rodzaj U/O, wydanie pierwszego wystąpienia. |
| fragment | `id` z units.sqlite (dotychczasowy) | Konkretna rewizja i pozycja. Zmienia się razem ze źródłem. W identity.sqlite pozostaje aliasem jednostki na zawsze. |

Rewizja opisuje wersję źródła, nie stan prawny. Pola `valid_from`, `valid_until`, `validity_basis` (revisions, unit_revisions) i `fetched` pozostają NULL, dopóki nie ma bezpośredniego źródła. Nie są wyprowadzane z daty wydania, pobrania ani z daty wejścia w życie aktu pierwotnego w ELI.

Tabele: `releases` (kolejność wydań i SHA units.sqlite), `acts`, `revisions`, `release_revisions` (która rewizja aktu była w którym wydaniu), `units` (tożsamość, wydanie i rewizja wycofania, możliwy następca), `unit_revisions` (jednostka ↔ rewizja ↔ fragment, etykieta, `seq`, SHA treści, rodzaj i pewność dopasowania).

### Dopasowanie między rewizjami

Gdy rewizja aktu się nie zmieniła, wszystkie identyfikatory przechodzą bez zmian. Gdy się zmieniła, jednostki nowej rewizji są łączone z niewycofanymi jednostkami poprzedniej w stałej kolejności kroków. Treść oznacza tekst bez własnego nagłówka („Art. 5.”) ze zwiniętymi odstępami.

1. `unchanged` (pewność 1,0): ta sama etykieta i ta sama treść. Duplikaty parowane w kolejności dokumentu.
2. `renumbered` (0,9): inna etykieta, identyczna treść, jedyna po obu stronach, co najmniej 30 znaków. Krótkie treści, np. „(uchylony)”, nigdy same nie przenoszą tożsamości.
3. `amended` lub `replaced`: ta sama etykieta, zmieniona treść. Jeśli etykieta występuje raz w starej i raz w nowej rewizji, to ten sam adres prawny, a więc ta sama jednostka (pewność 0,8; przy podobieństwie poniżej 0,3 `replaced`, 0,6). Powtórzona etykieta nie jest jednoznacznym adresem, więc te wystąpienia łączy tylko podobieństwo co najmniej 0,5.
4. `renumbered` (0,8 × podobieństwo): inna etykieta, podobieństwo co najmniej 0,85, a stara jednostka leży między tymi samymi już dopasowanymi sąsiadami. Przy podobieństwie 0,5–0,85 wynik jest niepewny: nowa jednostka dostaje nowe ID, a stara zostaje wycofana z polem `successor` i `successor_similarity`.

Podobieństwo to współczynnik Jaccarda trójek słów. Pozostałe nowe jednostki dostają nowe ID z kolejnym wolnym numerem wystąpienia (licząc wycofane). Pozostałe stare są wycofane: `retired_release` i `retired_revision` wskazują wydanie i rewizję, w których zniknęły.

Cztery przypadki z testów: (1) artykuł dodany w środku dostaje nowe ID, a dalsze zachowują swoje; (2) zmiana numeru przy tej samej lub bardzo podobnej treści zachowuje ID z nową etykietą, przy dużej zmianie powstaje nowe ID i wskazanie możliwego następcy; (3) usunięty fragment ma nagrobek z wydaniem i rewizją zniknięcia; (4) dwa art. 38a zachowują `art-38a` i `art-38a:2`, trzeci dostaje `art-38a:3` także wtedy, gdy stoi między nimi, a po zniknięciu pierwszego kolejny nowy dostaje `art-38a:4`, nie `art-38a`.

### Gwarancje i ich brak

- Gwarantowane: ta sama rewizja daje te same ID w każdym wydaniu; ID nigdy nie wraca do innej jednostki; każdy fragment kiedykolwiek wydany rozwiązuje się do jednostki (w tym wydaniu, jako nagrobek albo jako akt spoza wydania); nieznane granice obowiązywania są NULL.
- Niegwarantowane: że jednostka odpowiada jednemu przepisowi. Podział jest heurystyczny (flaga `tentative`). Gdy ekstrakcja przesunie granice, dopasowanie może uznać fragment za nowy albo połączyć niewłaściwe wystąpienia powtórzonej etykiety. Dlatego każde dopasowanie ma `match` i `confidence`, a niepewne przeniesienie nie zachowuje ID. Wycofanie oznacza zniknięcie z pliku źródłowego, nie uchylenie przepisu. Powrót aktu do wcześniejszej rewizji (A→B→A) oraz ponowne pojawienie się wycofanej jednostki nie są obsługiwane: pierwszy przerywa budowę, drugi daje nowe ID.

### Interfejsy i stare adresy

CLI `unit`, MCP `get_unit` i `/api/unit` (wspólne Explorer.unit) przyjmują fragment tego wydania, `unit_id` albo fragment z wcześniejszego wydania. Fragment można podać jako `fragment:<hex>`. MCP przyjmuje tylko tę postać lub `unit_id` (MCP.md). Historię jednostki zwracają CLI `history` i MCP `unit_history`, a rewizje aktu `act-history` i `act_history`. Odpowiedź zawiera dotychczasowe pola, a dodatkowo `status` (`current`), `unit_id`, `revision_id`, `match`, `confidence` i `resolved_from` (podany identyfikator, jeśli wskazywał inny fragment). Dla wycofanej jednostki odpowiedź ma `status: removed`, `removed_in_release`, `removed_in_revision`, ostatnią etykietę, wydanie i fragment, bez treści. `units`, `list_units`, `/api/contents` i wyniki `find` mają pole `unit_id`. Pole `id` nadal jest fragmentem, bo do jego rowid odnoszą się lookup.sqlite i wektory. Interfejs WWW tworzy linki `#unit?id=<unit_id>`, a stare `#unit?id=<fragment>` dalej działają.

Wydania są osobnymi katalogami. Budowa nowego niczego nie zmienia w poprzednim, więc powrót to uruchomienie `--release` ze starym katalogiem. Stare wydanie zna wyłącznie ID nadane do jego chwili. ID i fragmenty po raz pierwszy nadane później dają błąd „Unknown segment ID in this release”. Jednostka usunięta później jest w starym wydaniu zwykłą bieżącą jednostką. Jednostka aktu, którego nie ma w danym wydaniu, daje błąd z ostatnim wydaniem, w którym występowała. Brak identity.sqlite wyłącza aliasy, a pole `unit_id` ma wartość null.

W wydaniu z 15 grudnia 2026 r. identity.sqlite zbudowano od zera: 14 618 aktów i rewizji, 254 114 jednostek. Wszystkie 254 114 dotychczasowe ID fragmentów rozwiązują się do tego samego tekstu. units.sqlite, lookup.sqlite i wektory pozostały bez zmian (ta sama suma SHA-256).
