# Przeglądarka WWW: adresy i widoki

`lexscope.py … web` uruchamia przeglądarkę tylko na 127.0.0.1. Strona działa bez sieci (bez CDN i zewnętrznych czcionek), a CSP to `default-src 'self'`. Dane pobiera z `/api/*` tylko do odczytu. Treść aktów, obwieszczeń, orzeczeń i znalezisk wstawia jako tekst.

## Schemat adresów

Adres widoku jest częścią po `#`: `#nazwa?parametr=wartość&…`. Parametry są kodowane jak w URLSearchParams, więc `/` w ELI może pojawić się jako `%2F`. Oba zapisy działają. Linki generowane przez aplikację (web/route.js, `Lex.build`) mają stałą kolejność parametrów: `q, mode, history, eli, relation, direction, id, a, b, label, series, type, status, unit, offset, rout, rin, raw`. Puste parametry są pomijane. Brak nazwy oznacza `home`.

| Widok | Adres | Parametry |
|---|---|---|
| Start | `#home` | |
| Wyniki: przepisy | `#find?q=…&mode=…&history=1` | `mode`: hybrid, text, inflected, semantic; `history=1` dołącza akty spoza domyślnego zakresu (przełącznik „Zakres aktów”, gdy wydanie ma historię); takie wyniki mają znacznik „historia” |
| Wyniki: akty po tytule | `#acts?q=…&offset=…` | tytuł, skrót (kc, kpa, pzp…), ELI albo „Dz.U. 2010 poz. 857” |
| Wyniki: orzeczenia, obwieszczenia | `#judgments?q=…&mode=…`, `#notices?q=…` | bez modułu orzeczeń ekran pokazuje polecenia instalacji z JUDGMENTS.md; przy `--judgments-root` wyszukuje w module użytkownika, `mode=hybrid` przy `--model` |
| Spis jednostek aktu | `#act?eli=DU/2010/857&label=…&offset=…` | `label` filtruje po oznaczeniu |
| Przepis | `#unit?id=DU/2010/857:art-38a:2&offset=…&rout=…&rin=…` | `id` to trwały unit_id; pod tekstem panel „Przepis w kontekście” z `/api/explore` (N10): wersja i zastrzeżenia, historia, porównanie, graf ELI, znaleziska, orzeczenia albo instrukcja dodania modułu |
| Powiązania aktu | `#links?eli=…&relation=…&offset=…` | |
| Graf powiązań | `#graph?eli=…&relation=…&direction=…` | `direction`: in, out, both (domyślnie). Jeden akt i najbliżsi sąsiedzi z ELI, najwyżej 40, z listą pod grafem |
| Oś zmian | `#timeline?eli=…` | |
| Porównanie dwóch jednostek | `#compare?a=ID&b=ID` | bez `b` pokazuje wybór drugiej jednostki |
| Kalkulator sumy limitów | `#limits?id=ID&b=ID` | `b` opcjonalny (druga jednostka) |
| Znaleziska | `#findings?q=…&series=…&type=…&status=…&eli=…&unit=…&offset=…` | stan filtrów w całości w adresie |
| Znalezisko | `#finding?id=fd-…` | przepis w tym wydaniu (bezpośredni, kandydat, korekta), warstwy, stan po aktualizacji, oceny ręczne; czytnik przepisu pokazuje „Znaleziska przy tym przepisie” |
| Obwieszczenie | `#notice?eli=…&offset=…` | |
| Orzeczenie | `#judgment?id=…&offset=…&raw=1` | |
| Pokrycie | `#coverage` | „O danych”: tabela „Licznik i mianownik” (filtr, licznik, mianownik i jego źródło; procent tylko przy znanym mianowniku), brakujące akty, OCR, niepewne wersje, duplikaty; orzeczenia osobno na źródło, bez sumy i bez mianownika „wszystkich spraw w Polsce” |

Trwałe linki opierają się na stałych identyfikatorach: unit_id (`ELI:art-38a:2`, gdzie końcowy numer odróżnia powtórzone oznaczenia), ELI, id znaleziska `fd-…` i id orzeczenia. Przycisk „Kopiuj link” w nagłówku widoku kopiuje pełny adres przez Clipboard API. Gdy ono nie działa, pokazuje zaznaczone pole z adresem do skopiowania ręcznie.

Starsze adresy nadal działają:

- `#unit?id=` z dawnym identyfikatorem fragmentu albo hashem treści otwiera tę samą jednostkę. Aplikacja zamienia go potem w pasku adresu (history.replaceState) na unit_id. To samo dotyczy `a`/`b` w `#compare` i `id`/`b` w `#limits`.
- Aliasy nazw: `search`, `szukaj` → `find`; `ustawa`, `akt` → `act`; `przepis` → `unit`; `porownaj` → `compare`; `limity` → `limits`; `os` → `timeline`.
- Nieznana nazwa widoku otwiera start.

Ręcznie poprawione kwoty w kalkulatorze nie trafiają do adresu. Link prowadzi do wartości odczytanych z tekstu.

## Klawiatura

| Klawisz | Działanie |
|---|---|
| `/` | fokus w polu wyszukiwania |
| `g` | fokus w polu „Przejdź do numeru” (w akcie lub przepisie) |
| `j` / `→` | następna jednostka w akcie |
| `k` / `←` | poprzednia jednostka w akcie |
| `Enter` w polu numeru | przejście do jednostki. Gdy oznaczenie się powtarza, pokazuje listę do wyboru. |
| `Esc` w polu numeru | czyści pole i podpowiedzi |
| `↓` / `↑` w podpowiedziach | wybór pozycji |

Skróty nie działają, gdy fokus jest w polu tekstowym lub liście wyboru, ani z Ctrl, Alt lub Meta. Pierwszy Tab na stronie pokazuje link „Przejdź do treści”. Po zmianie widoku fokus trafia na nagłówek h1.

## Plakietka wersji

Wynik wyszukiwania, karta znaleziska, porównanie, kalkulator i oś zmian mają tę samą plakietkę wersji z jednego zapytania zbiorczego (`Explorer.badges`). Mówi ona, czy lokalny tekst to pierwotna publikacja aktu zmienionego później, czy istnieje obwieszczenie i czy po nim były jeszcze zmiany.

## Kalkulator sumy limitów

`tools/limits.py` (wspólny dla CLI `limits ID`, MCP `unit_limits` i `/api/limits`) odczytuje z przepisu wiersze „w roku 2024 – 1 200 000 zł” (także zakresy lat i tabele) oraz kwotę „łącznie/wynosi/ogółem”. Liczy sumę w groszach i porównuje ją z kwotą podaną w tekście, z latami z zapowiedzi „na lata X–Y” i z rozbiciem „w tym/z tego”. Wynik to suma tekstowa, nie ocena prawna. Gdy przepis nie ma takich wierszy, wynik to `no_pattern`. Można wtedy wpisać kwoty ręcznie.

## Testy

- `node web/route.test.js` sprawdza adresy, aliasy, skok do numeru i kwoty.
- `.venv/bin/python -m unittest test_d02 test_interfaces` zawiera testy parsera, wyszukiwania tytułów, różnic, osi zmian i zgodności web/CLI.
- `python-z-playwright tools/browser_views.py --url http://127.0.0.1:PORT --out data --prefix d02` wykonuje przebieg klawiaturą (1280×800) i na telefonach (390×844, 360×740, dotyk). Sprawdza przepełnienie, cele dotyku ≥ 44 px, nagłówki, nazwy kontrolek i błędy konsoli. Opcja `--only keyboard|phone` ogranicza przebieg. `--suite d02` (pełne wydanie), `--suite n10` (ścieżka N10: wynik → przepis w kontekście → porównanie → graf → znaleziska → orzeczenia albo instrukcja → pokrycie; działa też na wydaniu testowym) albo `all` (domyślnie).
- `.venv/bin/python -m unittest test_exploration` sprawdza te same identyfikatory i źródła w CLI, `/api` i MCP bez modułu orzeczeń i z fikcyjnym modułem.
