# Faktyczna wersja aktów zmienianych

Wydanie indeksuje pierwotną publikację aktu. Dla aktów oznaczonych original_with_amendments tekst lokalny nie jest bieżącym brzmieniem. tools/versions.py ocenia, czego można się dowiedzieć o wersji z lokalnych danych. Porównuje wykaz zmian z najnowszego obwieszczenia o tekście jednolitym z listą aktów zmieniających w ELI.

```sh
python -m tools.versions data/releases/2026-12-15
python lexscope.py --release data/releases/2026-12-15 version DU/2005/181
```

Wejścia są tylko czytane: relations.sqlite, notices.sqlite, cache/eli/act i sync.json. Wynik versions.sqlite powstaje w pliku tymczasowym. Po PRAGMA quick_check zastępuje poprzednią wersję. Przebuduj go po każdej zmianie relations.sqlite lub notices.sqlite. Budowa trwa około sekundy.

Ten sam odczyt (Explorer.version) obsługuje CLI version, narzędzie MCP act_version i /api/version. Zestawienie trafia do lexscope.py coverage i /api/info w polu versions. Interfejs WWW pokazuje stan na stronie aktu z dowodami, a skrót w czytniku przepisu i w powiązaniach.

## Kategorie

| Kategoria | Znaczenie |
| --- | --- |
| no_notice | ELI nie wskazuje obwieszczenia. Dostępny jest tylko tekst pierwotny, a brzmienie po zmianach jest nieznane. |
| later_amendments | ELI wymienia akt zmieniający ogłoszony po dniu wydania obwieszczenia. Tekst jednolity go nie obejmuje. |
| notice_matches_eli | Odczytano załącznik i wykaz zmian. Każdy akt zmieniający z ELI jest w wykazie albo poprzedza tekst bazowy, a każda pozycja wykazu jest znana ELI. Brak późniejszej zmiany w lokalnych metadanych ELI. Nie oznacza to aktualności. |
| notice_unverified | Obwieszczenie istnieje, ale porównania nie zakończono albo wykazy się różnią. Powód podaje pole reasons. |

Żadna kategoria nie stwierdza, że tekst jest aktualny. Gdy ELI pomija zmianę, ocena też jej nie zobaczy.

## Reguły

1. Parser czyta obwieszczenie do nagłówka „Załącznik do obwieszczenia”, najwyżej 10 stron. Szuka tekstu bazowego, czyli adresu po tytule aktu, oraz pozycji po „z uwzględnieniem zmian wprowadzonych”. Czyta też wyłączenia po „nie obejmuje”. Rocznik pozycji „Dz. U. poz. N” pochodzi z pierwszej daty „z dnia … r.” w tej pozycji. Jawne „z RRRR r.” ma pierwszeństwo.
2. Każdy akt zmieniający z ELI dostaje klasę. listed oznacza obecność w wykazie. later oznacza ogłoszenie po dniu wydania obwieszczenia. before_base oznacza pozycję Dz.U. wcześniejszą niż tekst bazowy, który musi być aktem pierwotnym albo obwieszczeniem znanym ELI. Pozostałe są undated albo unlisted. Kolejność publikacji wynika z pary rok i pozycja, jak w tools/chronology.py. Daty służą tylko do granicy podpisania. Bez daty o kolejności decyduje pozycja.
3. Zmiana z wykazu wchodząca w życie po dacie obwieszczenia daje notatkę deferred_effect. Jest uwzględniona, więc nie liczy się jako późniejsza. Ostrzeżenie changes_after_publication w relations.sqlite porównuje daty wejścia w życie. Dlatego 4 z 368 takich aktów mają notice_matches_eli.
4. Sprostowania oraz zmiany aktów zmieniających, rozpoznane po tytule w ELI, dają notatkę listed_indirect. Inne pozycje wykazu nieznane ELI dają powód listed_not_in_eli.
5. Obwieszczenia z rocznika Dz.U. sprzed 2012 r. nie są analizowane (legacy_format). Ich PDF zawiera często cały numer dziennika. Dla tych aktów rozstrzygają tylko daty: later albo notice_unverified.
6. Uchylenie i wygaśnięcie z rekordu ELI (repealDate, expirationDate, inForce, Akty uchylające, Uchylenia wynikające z) trafia do pola repeal. Nie zmienia kategorii.

Każdy rekord zawiera evidence z pozycjami wykazu (surowy tekst i identyfikatory), wyłączeniami, stroną załącznika oraz klasami aktów zmieniających z linkami ELI. Pola reasons i notes oraz explanation po polsku są tworzone tylko z tych danych. links obejmuje publiczne strony ELI aktu i obwieszczenia. Pole local_notice mówi, czy tekst obwieszczenia jest w lokalnym indeksie.

## Stan na 15 grudnia 2026 r.

Ocena objęła 3 022 akty: 1 175 bez obwieszczenia i 1 847 z obwieszczeniem. Spośród tych ostatnich 364 ma późniejsze zmiany, 1 463 zgadza się z ELI, a 20 pozostaje niezweryfikowanych. Załącznik i wykaz odczytano w 1 839 obwieszczeniach, czyli we wszystkich nowszych z warstwą tekstową. Wyłączenia znaleziono w 1 839. Poza analizą zostało 7 obwieszczeń w dawnym formacie i 1 PDF bez tekstu.

Wśród 20 niezweryfikowanych 14 ma w wykazie zmianę, której ELI nie przypisuje aktowi. Te akty zmieniające istnieją na listach rocznych ELI. Wszystkie 18 takich przypadków w wydaniu to luki w powiązaniach ELI, bo żadna z tych zmian nie jest przypisana innemu aktowi z wydania. W DU/2017/744 ELI dodatkowo łączy akt z rozporządzeniem dla innego obszaru Natura 2000.

Ręczna kontrola objęła 30 obwieszczeń z różnych dekad, statusów i kategorii (test_versions_cases.json). Znalazła trzy błędy parsera, poprawione i objęte testem regresji. Pierwszy to rocznik brany z daty ustawy w tytule pozycji. Drugi to przypis o dziale administracji wpleciony w wykaz. Trzeci to filtr przypisów, który odrzucał tytuły zawierające „zakres działania”.

Znane ograniczenia: liczba wyłączeń liczy cytowane bloki „który stanowi”, a nie przepisy. Klauzula „oraz zmian wynikających z przepisów ogłoszonych przed dniem” jest odczytywana, ale nie wystąpiła w rozporządzeniach tego wydania. Ocena nie sprawdza treści załącznika przepis po przepisie.

## Rodzaj tekstu (N02)

Każdy akt ma jeden z rodzajów tekstu: `announced` (ogłoszony, PDF O z ELI albo kopia z Dziennika Ustaw), `unified` (ujednolicony, PDF U z ELI, opracowanie redakcyjne), `consolidated` (jednolity, załącznik obwieszczenia w notices.sqlite) i `unknown`. Dla aktów zakresu domyślnego rodzaj wynika z pliku wybranego według szczegółów ELI. Akty historyczne zapisują w acts.jsonl `text_kind`, `basis` i `claimed_variant`. Rodzaj jest znany tylko wtedy, gdy szczegóły ELI potwierdzają wariant pliku. Kopia lokalna bez szczegółów ma `unknown`. Rodzaj tekstu nie mówi, jakie było brzmienie na dany dzień. Pola `valid_from` i `valid_until` w identity.sqlite pozostają NULL.
