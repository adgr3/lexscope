# Odesłania między jednostkami

Warstwa B05 wskazuje, do jakiego przepisu odsyła konkretna jednostka tekstu. Plik references.sqlite jest pochodny i można go odtworzyć. Skrypt czyta units.sqlite, identity.sqlite, relations.sqlite, acts.sqlite i opcjonalnie versions.sqlite. Nie zmienia tych plików i nie łączy się z siecią.

```sh
python -m tools.references data/releases/2026-12-15
```

Budowa trafia najpierw do pliku tymczasowego. Po `PRAGMA quick_check` zastępuje poprzedni plik. Na wydaniu z 15 grudnia 2026 r. trwa około 64 s, używa około 1,1 GB RAM i tworzy plik 539 MB. Po każdej zmianie units.sqlite, identity.sqlite albo relations.sqlite przebuduj warstwę. Explorer porównuje skrót units.sqlite zapisany w meta i odmawia odczytu niezgodnej kopii.

## Dwa źródła

- `metadata` obejmuje wpisy ELI „Podstawa prawna z art.” z polem art. To 11 304 linki z jednostki Początek aktu wykonawczego. Miejsce cytatu wyszukuje się w preambule, jeśli da się je znaleźć.
- `text` obejmuje odesłania odczytane z treści jednostek. Mogą być wewnętrzne, zewnętrzne albo dotyczyć aktu nowelizowanego.

Źródła są zapisywane osobno i nie są scalane. W 9 434 z 10 495 rozstrzygniętych linków metadanych tekst wskazuje tę samą jednostkę.

## Zapis linku

Tabela links przechowuje jeden adres, na przykład art. 5 ust. 2 albo jeden element listy „art. 5, 7 i 9”. Zapisuje:

- źródło: source_unit_id, source_fragment oraz offsety start i end w tekście jednostki; cite_start i cite_end obejmują też wskazanie aktu;
- treść cytatu w cited, odczytany adres address i rodzaj jednostki kind;
- cel: target_eli, target_unit_id i target_fragment; target_unit_id ma wartość NULL, gdy jednostki nie dopasowano;
- w przypadku adresu z Dz.U. także cited_address i address_mapping: direct, notice, notice_by_date, date_override albo unknown;
- regułę rule, status, powód reason, liczbę pewności confidence, ocenę grade i flagi flags;
- dane do oceny czasu: source_text i target_text, czyli O dla tekstu pierwotnego albo U dla ujednoliconego, oraz source_published i target_published.

Tabela targets przechowuje wszystkie jednostki celu. Role to resolved, candidate, range_start, member i range_end. Zachowuje też powtórzone etykiety, na przykład obie jednostki Art. 38a ustawy o sporcie.

## Statusy

| status | znaczenie | liczba |
|---|---|---|
| resolved | jedna jednostka celu | 506 056 |
| ambiguous | kilka jednostek o tym numerze albo kilka aktów pod adresem | 6 013 |
| range | zakres rozwinięty na jednostki (pełny lub częściowy) | 10 114 |
| act_only | akt jest lokalnie, ale przepisu nie dopasowano lokalnie | 22 458 |
| act_not_local | akt rozpoznany, ale brak jego tekstu w wydaniu albo jest spoza Dz.U. | 78 876 |
| act_unidentified | nie ustalono aktu | 31 252 |
| unparsed | brak czytelnego numeru | 3 051 |

Razem jest 657 820 linków: 11 304 z metadanych i 646 516 z tekstu. Brak dopasowania zawsze ma powód. Statusy act_only według powodów:

- not_in_consolidated_text: 10 362;
- not_found_segmentation: 8 644;
- possibly_added_later: 1 501;
- added_by_this_amendment: 704;
- range_not_found: 701;
- unit_kind_mismatch: 309;
- target_unsplit: 237.

Statusy act_not_local według powodów:

- not_in_release: 45 034;
- not_dz_u: 33 842.

Statusy act_unidentified według powodów:

- act_name_unresolved: 9 049;
- designator_not_found: 5 841;
- bare_act_noun: 5 011;
- anaphora_ambiguous: 3 607;
- date_ambiguous: 3 405;
- amended_act_unknown: 2 205;
- anaphora_without_antecedent: 1 339;
- annex_reference: 757;
- date_not_found: 38.

Pełny opis każdego powodu zawierają słowniki REASONS i FLAGS w tools/references.py. Interfejsy zwracają je także po polsku w polach status_label i reason_label.

**Brak dopasowania nie oznacza wady prawa.** Opis brzmi: „nie dopasowano lokalnie”. Przyczyną może być stan lokalnej kopii, czyli tekst pierwotny zamiast ujednoliconego, luka w podziale na jednostki albo brak aktu w wydaniu. Powodem może być też zmiana w czasie, na przykład przepis dodany, uchylony lub przenumerowany później. Może to być również ograniczenie parsera.

## Czas i wersje

Odesłanie dotyczy brzmienia z daty tekstu źródłowego, a lokalny cel może być inną wersją. Narzędzie nie wybiera wersji, tylko zapisuje następujące flagi:

- target_original_amended: lokalnie jest tekst pierwotny, a ELI wymienia zmiany;
- target_amended_after_citation: akt docelowy zmieniano po dacie publikacji źródła;
- target_version_differs: zbiorcze ostrzeżenie, że brzmienie może się różnić;
- cited_consolidated_text: adres Dz.U. wskazuje obwieszczenie o tekście jednolitym, a akt ustalono przez powiązanie ELI.

Przykład: rozporządzenie DU/2016/2110 wydano na podstawie „art. 38a ustawy z dnia 11 lutego 2016 r. o zmianie ustawy o działach … (Dz. U. poz. 266 i 1592)”. Lokalny tekst DU/2016/266 jest pierwotny. Art. 38a dodano poz. 1592, więc link ma status act_only, powód possibly_added_later i flagi target_original_amended oraz target_version_differs. Takiego linku nie należy traktować jako błędnego odesłania. W przepisach nowelizujących status act_only z powodem added_by_this_amendment opisuje dodawany przepis, którego nie ma w starszej kopii celu.

## Pewność

Wartość confidence ma zakres 0–1. Najpierw jest liczona z reguły identyfikacji aktu, na przykład:

| reguła | wartość |
|---|---:|
| internal | 0,95 |
| dzu_address | 0,95 |
| eli_hint | 0,9 |
| dzu_notice | 0,9 |
| date_unique | 0,85 |
| amendment_instruction | 0,8 |
| date_title | 0,8 |
| act_name_unique | 0,8 |
| anaphora_unit | 0,75 |
| quoted_text | 0,7 |
| act_name_latest | 0,65 |
| basis_statute | 0,6 |
| designator_later | 0,6 |
| title_only | 0,55 |

Następnie odejmuje się kary za flagi:

| flaga | kara |
|---|---:|
| finer_address | 0,05 |
| year_inferred | 0,05 |
| source_mojibake | 0,05 |
| within_range_label | 0,15 |
| address_title_conflict | 0,15 |
| superscript_suspect | 0,25 |
| footnote_suspect | 0,25 |
| address_date_conflict | 0,25 |
| notice_title_differs | 0,25 |
| target_in_quote | 0,3 |

Status ambiguous obniża wartość o 0,3, a range o 0,05. Oceny są następujące: high dla co najmniej 0,8, medium dla co najmniej 0,55, a w pozostałych przypadkach low. Przy statusach act_only i act_not_local confidence dotyczy tylko rozpoznania aktu. Jeśli aktu nie ustalono, wartość wynosi 0.

Wyniki według ocen to 323 252 linki high, 257 063 medium i 77 505 low.

## Ręczna kontrola

Losowa próba warstwowa objęła 75 linków (seed 505). Werdykty i krótkie fragmenty znajdują się w pliku test_references_cases.json. Część fragmentów sprawdza test_references.RealTextCases.

| status | trafne / próba |
|---|---|
| resolved | 15 / 15 |
| ambiguous | 12 / 15 (właściwa jednostka wśród kandydatów) |
| range | 9 / 10 |
| act_only | 7 / 15 (1 nierozstrzygnięty) |
| act_not_local | 10 / 10 |
| act_unidentified | 10 / 10 (żaden nie wskazuje złego aktu) |

Najczęstsze błędy:

- akt jest wskazany dopiero po długiej liście przepisów albo po tekście uszkodzonym przez OCR;
- w cytowanej nowelizacji nie rozpoznano aktu nowelizowanego;
- jeden PDF zawiera kilka pozycji Dz.U.;
- nagłówki zniekształcone przez OCR wyglądają jak odesłania;
- część powiązań ELI między obwieszczeniem a aktem jest błędna. Oznacza je flaga notice_title_differs.

Tekst ujednolicony zawiera brzmienie obecne `[...]` i przyszłe `<...>`. Daje to status ambiguous zamiast wyboru jednej wersji. Próbę zbadano na jednym wydaniu. Przy tej liczbie przypadków wyniki są orientacyjne. Pełny raport generuje się lokalnie do pliku data/b05-report.json. Plik jest ignorowany przez git.

## Interfejsy

- CLI: `lexscope.py refs ID [--direction both|out|in] [--status S] [--limit N] [--offset N]`. Jako ID można podać unit_id albo fragment.
- MCP: narzędzie tylko do odczytu `unit_references`.
- API: `/api/references?id=…&direction=…&offset=…&status=…`.
- Czytnik jednostki pokazuje listy wychodzących i przychodzących odesłań z oznaczeniami statusu i stronicowaniem. Niedopasowane odesłania pokazuje jako tekst z powodem i linkiem ELI.
- Raport pokrycia i `/api/info` zawierają sekcję `references`.

Wszystkie interfejsy korzystają z tej samej funkcji `tools.references.unit_links`.

## Ograniczenia

- Parser opiera się na regułach. Nie odczytuje odesłań opisowych, na przykład „przepisy rozdziału 3”, ani przepisów załączników. Te drugie mają powód annex_reference.
- Wiele poziomów adresu w jednym elemencie upraszcza. Na przykład „pkt 3 lit. c i pkt 4 lit. d” zapisuje jako pkt „3 i 4”, lit „c i d”. Jednostką celu pozostaje artykuł albo paragraf.
- Akty spoza Dz.U., w tym prawo UE i umowy, są rozpoznawane tylko jako not_dz_u i nie wskazuje się ich jednostek.
- Nazwy aktów rozpoznaje według tytułów ELI. Nie rozwija skrótów zdefiniowanych w akcie, takich jak „Pzp” czy „ustawa o podatku dochodowym”.
