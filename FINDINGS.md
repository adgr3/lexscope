# Znaleziska (D01)

Znaleziska to pozycje z katalogu wyników wcześniejszego badania prawa (serie D1, D3–D6, D8,
D9, M1 i mechaniczna kontrola cytatów). Lexscope je importuje, deduplikuje, wiąże z lokalnymi
jednostkami i pokazuje w CLI, MCP i przeglądarce. Nie weryfikuje ich ponownie. Teksty ze źródła
są danymi: zapisujemy je bez zmian i wyświetlamy po escapowaniu.

## Import

```sh
.venv/bin/python -m tools.findings import <katalog results> --release data/releases/RELEASE
```

- Wynik: `<release>/findings.sqlite` (pochodny, do odbudowania; `--out` zmienia miejsce).
  Import pisze plik tymczasowy, sprawdza `PRAGMA quick_check` i podmienia plik atomowo.
  Innych plików wydania nie zmienia. Katalog `data/` jest poza gitem.
- Raport: `data/d01-import-report.json` (`--report`): użyte pliki z sumami SHA-256, pliki
  nieimportowane z powodem, linie nieodczytane, pominięte sekcje, scalenia, pary „możliwe,
  że to samo”, akty nieustalone i zmiany historii.
- Kolejność: `quote_check.md`, potem D1, D3, D4, D5, D6, D8, D9, M1. `REPORT.md` dodaje
  wystąpienia do istniejących pozycji. Brak pliku serii to wpis w raporcie, nie błąd.
- Każdy parser serii odczytuje znany układ pliku. Wiersz tabeli bez ELI, wiersz o złej liczbie
  kolumn, nagłówek bez numeru czy rekord JSON bez adresu trafiają do `unparsed`.
- Sekcje bez znalezisk (odrzucone, obserwacje, tabele werdyktów modelu) trafiają do
  `skipped_sections` z liczbą pozycji.

## Rekord

| Pole | Znaczenie |
|---|---|
| `id` | `fd-` + skrót z serii i klucza źródła: numeru pozycji (`D3 #12`) albo ELI i podtypu dla tabel (`D4`, `M1`, metadane `D5`). Nie zależy od kolejności w pliku. |
| `series`, `also_in` | Seria główna i inne pliki, w których pozycja występuje. |
| `source_ref`, `source_refs` | Własne oznaczenia źródła, np. `D6 #139`, `D5 #3 (D07)`. |
| `title`, `claim`, `detail` | Nagłówek, teza i opis ze źródła. |
| `eli`, `act_title`, `act_method` | Akt. Metoda: `structured` (JSON serii), `quote_check`, `table_row`, `finding` (ELI przy nazwie aktu), `alias`/`title` (ustalone przez importer z nazwy), `section`. |
| `act_conflicts`, `act_refs` | Inne akty wskazane w wystąpieniach i adresy z danych JSON. |
| `provision`, `label`, `unit_id`, `fragment_id`, `unit_candidates` | Przepis i lokalna jednostka. Przy powtórzonych etykietach bez rozstrzygającego cytatu `unit_id` jest puste, a kandydaci są wymienieni. |
| `quotes`, `quote_match` | Cytaty i wynik ich położenia w lokalnym tekście. |
| `version_category` | Kategoria wersji aktu z `versions.sqlite`. |
| `sources`, `judgments` | Publiczne odnośniki (ELI, ISAP, SAOS) i orzeczenia (sygnatura, sąd, data, ID SAOS). |
| `dates` | `reported`: daty raportów. `about`: daty, których dotyczy pozycja, każda z opisem. |
| `verification_type`, `evidence` | Typ główny i wszystkie ślady weryfikacji. |
| `caveats`, `qualifiers` | Zastrzeżenia źródła i importera; kwalifikatory źródła (słabsze, drobne…). |
| `status` | Stan pozycji. |
| Tabele `occurrences`, `related`, `history`, `runs` | Wystąpienia z plikiem i liniami, pary „możliwe, że to samo”, historia zmian, przebiegi importu. |

## Słowniki

Typ weryfikacji (`verification_type`):

| Wartość | Znaczenie | Serie |
|---|---|---|
| `formal_date_test` | Formalny test dat na danych ELI (Lean, skrypt dat) | D1, D3, D4-A, D5, D8 |
| `court_ruling` | Wada opisana w orzeczeniu | D9 |
| `interpretation` | Ocena analityczna po wskazaniu modelu | D6 |
| `metadata_check` | Porównanie metadanych ELI/ISAP z tekstem | M1, tabela metadanych D5, D4-B |
| `quote_check` | Tylko kontrola cytatu | pozycje znane wyłącznie z `quote_check.md` |
| `unverified` | Brak opisu metody | rezerwa |

Typ główny wynika z serii. Inne ślady trafiają do `evidence` i nigdy nie podnoszą typu:
potwierdzenie z D9 przy pozycji D6 pozostaje interpretacją z dowodem `court_ruling`.

Status (`status`): `confirmed` (potwierdzone w źródle, bez ponownej weryfikacji),
`needs_review` (źródło zostawiło nierozstrzygnięte), `observation` (źródło nie liczy jako
wady), `as_reported` (tylko w zestawieniu lub danych JSON), `disputed`, `superseded`,
`retracted` (gdy źródło tak oznaczy), `withdrawn` (pozycja zniknęła ze źródła przy kolejnym
imporcie).

Położenie cytatu (`quote_match`): `exact`, `normalized` (odstępy, typografia, stopki stron,
przypisy), `letters` (tylko litery i cyfry), `partial`, `not_found`, `no_quote`,
`act_not_local`, `no_act`. Krótki fragment liczy się tylko w nazwanym przepisie. Brak cytatu
w lokalnym tekście to zastrzeżenie z rodzajem tekstu i kategorią wersji, nie błąd.

## Deduplikacja i liczby

- Klucz: seria i numer źródła albo ELI z podtypem. Pozycje oznaczone w źródle jako duplikat
  lub połączone (`(duplikat #2)`, `(połączone z #15)`) dołączają do wskazanej.
- Wystąpienia z innych plików (`quote_check.md`, `REPORT.md`, JSON, potwierdzenia D9) dołączają
  do pozycji o tym samym oznaczeniu.
- Między seriami scalamy przy tym samym akcie i (a) tym samym błędzie metadanych albo (b) tej
  samej etykiecie, wspólnym cytacie co najmniej 25 znaków i podobieństwie słów ≥ 0,5.
  W obrębie serii decyduje numeracja źródła.
- Słabsze podobieństwo (ten sam przepis, wspólny cytat, ten sam akt UE, podobny tekst) daje parę
  „możliwe, że to samo” (`related`). Rekordy pozostają osobne.
- Każda liczba w interfejsach jest po deduplikacji. Obok podajemy surowe wystąpienia (`raw`).

## Historia

Historia tylko przybywa. Pierwszy import zapisuje `created`. Kolejny porównuje śledzone pola
(tytuł, teza, ELI, przepis, cytaty, typ, kwalifikatory, opis) i zapisuje `text_changed` (pole,
przed, po), `status_changed`, `withdrawn` (pozycja zniknęła; rekord zostaje) i `restored`.
Import bez zmian w źródle nie dodaje wpisów.

## Interfejsy

- CLI: `lexscope.py --release R findings [--type court_ruling]
  [--eli DU/…] [--unit ID] [--query …] [--limit] [--offset]` oraz `lexscope.py --release R finding ID`.
  Filtrów statusu i serii nie ma: rekord publiczny ma jedną etykietę (S03) i nie ma serii
  (S04, niżej). Roboczy plik importu zachowuje serie i statusy źródła tylko do pracy lokalnej
  (`tools.findings.list_findings(series=…, status=…)`, widok WWW roboczego pliku).
- MCP (tylko odczyt): `list_findings` (filtry jak w CLI, `unit_id`, `query`), `get_finding` (`finding_id`); MCP.md.
- Web: `/api/findings`, `/api/finding?id=…`, widoki `#findings` i `#finding`. Liczby są też
  w `lexscope.py coverage` i `/api/info` (`findings`). Pole `stale` mówi, że wydanie zmieniło
  się po imporcie.

## Przypięcie źródła, warstwy i korekty (N03)

Importuj wyłącznie publiczny, przypięty snapshot wyników. `--expect-commit SHA` przerywa import przy innym commicie, a `--require-pin` przy katalogu spoza czystego repozytorium Git. Przypięcie (`pin`) obejmuje commit, datę commita, podkatalog, stan `dirty` i SHA-256 listy plików. Zapisuje się w `runs.pin` i `meta.source_pin`, a pokazuje w imporcie i w karcie znaleziska. Git jest tylko czytany z `GIT_OPTIONAL_LOCKS=0`.

`get_finding` zwraca `model` z oddzielnymi warstwami. `observation` to teza, przepis, cytat, oznaczenia i daty raportu. `evidence_type` to typ główny i wszystkie typy śladów, zawsze z `proves_legal_error: false`. `lean_scope` mówi, co obejmuje formalizacja Lean (D1, D3, D5), a co zostaje poza nią. `assessment` zawiera w roboczym pliku importu status ze źródła i ostatnią ocenę ręczną, a w pliku publicznym wyłącznie etykietę „Wykryte przez AI”, wspólną informację i klasę redakcyjną. `after_update` to stan po aktualizacji prawa. Są też `reproduction`, `source` (przypięcie), `version` i `back_link` (WWW, CLI, MCP). Formalny test dat sam w sobie nie jest dowodem błędu prawnego. Ta uwaga jest pierwszym zastrzeżeniem każdej pozycji z testem dat i częścią `note`. „Potwierdzone w źródle” nie oznacza potwierdzonego błędu. `lean_scope.note` przy każdej pozycji mówi, że formalizacja w Lean sprawdza model danych (np. daty z ELI) i nie potwierdza wady prawnej.

Oceny i korekty ręczne tylko się dopisują:

```sh
.venv/bin/python -m tools.findings review FINDINGS ID --assessment agree|disagree|uncertain [--note …] [--by …]
.venv/bin/python -m tools.findings review FINDINGS ID --correct unit_id|provision|eli|claim|note --value …
```

Każdy wpis trafia do tabeli `reviews` i do `history` (zmiana `assessment` lub `correction`, poprzednia i nowa wartość). Wartości z importu się nie zmieniają, a korekty są widoczne obok nich w polu `corrected`. Ponowny import przenosi `reviews` i całą historię.

## Kontrola po zmianie przepisu (N03)

```sh
.venv/bin/python -m tools.findings check FINDINGS --release NOWE --baseline STARE --out CHECKS.sqlite [--report r.json]
```

Polecenie wyszukuje przepis każdego znaleziska w nowym wydaniu. Kolejno próbuje stałego `unit_id` przez identity.sqlite, potem fragmentu, potem etykiety. Tekst porównuje z wydaniem bazowym. Możliwe stany:

| Stan | Znaczenie |
|---|---|
| `unchanged` | tekst jednostki (lub całego aktu dla pozycji bez przepisu) bez zmian |
| `provision_changed` | tekst zmieniony |
| `provision_removed` | jednostka usunięta (nagrobek w identity) albo etykiety już nie ma |
| `ambiguous` | kilka kandydatów, np. dwa art. 38a bez rozstrzygającego cytatu |
| `needs_review` | brak ELI, aktu nie było lokalnie albo zniknął z wydania |

Testy deterministyczne liczone są od nowa lokalnie: położenie cytatu (`locate` jak przy imporcie), numeracja (liczba jednostek z etykietą, przy tezie o powtórzonym numerze `claim_still_holds`) oraz sumy limitów (`tools/limits.py`). Testów dat, orzeczeń, interpretacji i metadanych nie da się powtórzyć lokalnie. Gdy przepis się zmienił, trafiają do `not_recomputed`, a pozycja dostaje `review: true`. Wyniki przeliczone zapisują się w osobnym pliku (`check_runs`, `checks`, z kopią porównywanych wartości importu w `imported`). Plik znalezisk jest tylko czytany. Gdy obok findings.sqlite leży `findings-checks.sqlite`, CLI, WWW i MCP pokazują `update_state` na liście i `model.after_update` w karcie.

## Eksport publiczny (N03)

```sh
.venv/bin/python -m tools.findings export-public FINDINGS --out NOWY.sqlite [--report r.json] [--approved ids.txt]
```

Eksport zawsze trafia do nowego pliku i obejmuje tylko zatwierdzone wiersze. Źródło jest otwierane z `mode=ro`. Pomijane są wiersze `withdrawn`, `retracted` i `superseded`, wiersze spoza listy `--approved`, wiersze z dowodem głównym z orzeczenia (D9) oraz wiersze z materiałem orzeczniczym w tytule. Z pozostałych usuwane są rekordy orzeczeń, dowody `court_ruling`, odnośniki SAOS i portali orzeczeń, odwołania i wystąpienia D9 oraz teksty z markerami orzeczeń. Dotyczy to tez, opisów, zastrzeżeń, dat, opisów dowodów, historii, a dla cytatów przepisów tylko silnych markerów. Silne markery to sygnatury, SAOS, nazwy sądów i trybunałów oraz słowa wyrok, uzasadnienie i sygn. Ogólne słowa „sąd” i „orzeczenie” liczą się tylko w wierszach powiązanych z orzeczeniem, bo występują też w ustawach. Raport podaje każde pominięcie i redakcję z powodem i liczbą. Przed zapisem pliku skaner silnych markerów musi dać wynik pusty. Oceny ręczne nie są eksportowane.

Wynik `export-public` jest tylko materiałem do przeglądu redakcyjnego. Ma historię, wystąpienia ze ścieżkami i nie ma znacznika budowniczego, więc `package build` go odrzuca. Do paczki trafia wyłącznie plik z następnej sekcji.

## Publiczne znaleziska: jedyna droga do paczki (P01)

Roboczy `findings.sqlite` z importu zawiera prywatną historię korekt, materiał orzeczniczy, ścieżki plików źródłowych i oceny ręczne. Nie da się go spakować. Paczka `findings` przyjmuje tylko plik zbudowany od zera przez [tools/public_findings.py](tools/public_findings.py) i sprawdzony ponownie przy pakowaniu oraz instalacji. Testy: test_public_findings.py (wyłącznie fikcyjne dane spraw).

```sh
P=.venv/bin/python; R=data/releases/RELEASE
$P -m tools.public_findings draft-approvals RECORDS.jsonl --release "$R" --review-type agent_editorial --by NAZWA [--at RRRR-MM-DD] --out A.json
$P -m tools.public_findings build RECORDS.jsonl --approvals A.json --release "$R" --out NOWY/public-findings.sqlite
$P -m tools.public_findings verify NOWY/public-findings.sqlite [--approvals A.json] [--release "$R"]
$P lexscope.py package build "$R" --component findings --version V --out PACZKA.tar --public-findings NOWY/public-findings.sqlite --approvals A.json --sign-key KLUCZ.pem
```

### Wejście budowniczego

Funkcja `tools.public_findings.build(records_path, approvals_path, release, out, now=None)` (CLI `build`) przyjmuje dwa pliki i katalog wydania aktów. Z wydania czyta tylko `units.sqlite` i `acts.sqlite` (SHA-256) oraz `lookup.sqlite` (`units_sha256` do pola `stale`). Roboczego `findings.sqlite` nie czyta nigdy.

**(a) Rekordy publiczne, JSONL, wersja reguł `public-findings-rules-3` (S03).** Jeden obiekt w wierszu. Każde pole poniżej musi być obecne (opcjonalne jako `null`), innych pól nie ma, także w obiektach zagnieżdżonych. Wersje 1 i 2 oraz nieznane wersje są odrzucane (rekordy, listy akceptacji i pliki). Plik SQLite podany jako rekordy jest odrzucany.

Jedna etykieta. Każdy rekord publiczny ma jedyną publiczną etykietę **Wykryte przez AI** (`tools.public_findings.LABEL`) ze wspólną informacją: „Znaleziska pochodzą z automatycznej analizy. Nie przeszły niezależnej weryfikacji prawniczej. Mogą zawierać błędy lub pomijać istotny kontekst.” (`DISCLAIMER`). Rekord publiczny nie ma pola `status`. Wewnętrzne stany redakcji (`confirmed`, `needs_review`, `observation`, `disputed`) i decyzje audytowe (rodzaj przeglądu, akceptacje) zostają prywatne: na liście akceptacji, w rejestrze decyzji i w `records.private.jsonl` przeglądu. Nie trafiają do pliku SQLite, CLI, MCP, filtrów, opisów narzędzi ani WWW. Zachowane są zakres dowodu, kontrargumenty, alternatywne odczytania, zastrzeżenia, daty i sposób sprawdzenia.

Redaktorzy nadal piszą rekordy wewnętrzne według reguł 2 (`INTERNAL_RULES` = `public-findings-rules-2`: z polem `status`, bez `dates.source_checked`; `check_internal`). `tools.public_findings.to_public(record, source_checked)` zamienia taki rekord w publiczny: usuwa `status` i pochodzenie badań (`series`, `also_in`, `source_ref`, `source_refs`, `source_revision`, `discovery_method`), dopisuje `dates.source_checked`, resztę zostawia bez zmian i zwraca `(rekord publiczny, pola prywatne)`. Seria i metoda odkrycia rekordu, serie i numery pozycji prywatnych raportów oraz rewizje źródeł zostają prywatne (S04; seria `editorial` grupuje dokładnie pozycje z materiału sądowego, a `case_law_analysis` to nazywa): są tylko w rekordzie wewnętrznym i w `records.private.jsonl`, nigdy w rekordzie publicznym, na liście akceptacji ani w pliku SQLite. Budowniczy, `verify_db`, `draft-approvals` i lista akceptacji przyjmują wyłącznie reguły 3; rekord z którymkolwiek z tych pól jest odrzucany z prośbą o konwersję.

| Pole | Typ i ograniczenia |
|---|---|
| `id` | `fd-` + 16 znaków hex, losowe i unikalne; nie może dać się wyprowadzić z serii i numeru pozycji ani z klucza inwentarza P02 (sprawdzane dla numerów 1–1999) |
| `editorial_class` | `law_reproducible` (1) albo `interpretation_hypothesis` (2); klasa 3 (wymaga faktów sprawy) nigdy nie jest rekordem |
| `title` | do 300 znaków |
| `claim` | opis problemu, do 4000 znaków |
| `detail` | porównanie przepisów, do 12 000 znaków |
| `consequence`, `counter_argument`, `how_to_verify` | do 3000 znaków każde |
| `alternative_readings` | lista tekstów do 2000 znaków |
| `eli`, `act_title` | wymagane; `DU/RRRR/N` lub `MP/RRRR/N` |
| `provision`, `label` | tekst albo `null` |
| `unit_id` | stały ID jednostki albo `null`; `fragment_id`: 64 znaki hex albo `null` |
| `unit_candidates` | lista stałych ID |
| `provisions` | niepusta lista `{eli, provision, label, unit_ids}` |
| `acts_checked` | lista `{eli, wording (do 400 znaków), version_category}` – sprawdzone brzmienie każdego aktu |
| `quotes` | lista `{text (do 1500 znaków), match (exact, normalized), unit_ids}` |
| `quote_match` | najsłabsze `match` z `quotes` albo `no_quote` |
| `version_category` | słowo `[a-z_]` albo `null` |
| `sources` | lista `{label, url}`; `url` tylko `https://` w eli.gov.pl, isap.sejm.gov.pl, api.sejm.gov.pl, dziennikustaw.gov.pl, monitorpolski.gov.pl |
| `dates` | `{reported: [RRRR-MM-DD], analysed, law_as_of, source_checked, about: [{date, what}]}`, wszystkie dni `RRRR-MM-DD` (niżej) |
| `verification_type` | `formal_date_test`, `metadata_check`, `quote_check`, `text_comparison`, `interpretation` |
| `evidence` | lista `{type, detail, scope}`, typ jak wyżej |
| `caveats` | niepusta lista tekstów do 2000 znaków |
| `qualifiers` | lista wartości z `tools.findings.QUALIFIERS` |

Tylko w rekordzie wewnętrznym (reguły 2, `check_internal`): `status`, `series` (`quote_check`, `D1`, `D3`, `D4`, `D5`, `D6`, `D8`, `D10`, `D11`, `M1` albo `editorial`), `discovery_method` (`formal_date_test`, `metadata_check`, `text_comparison`, `regulation_statute_comparison`, `interpretation_analysis`, `case_law_analysis`, `mechanical_quote_check`), `also_in` (lista serii źródłowych bez `editorial`), `source_ref` i `source_refs` (tekst do 80 znaków zaczynający się od nazwy serii, lista takich tekstów; `source_ref` z serii rekordu) oraz `source_revision` (rewizja źródeł `nazwa@hex7-64`, kilka połączonych `+`, bez ścieżek).

Trzy daty rekordu (nie zastępują się nawzajem, żadna nie jest przepisywana mechanicznie):

- `analysed` – dzień pierwotnej analizy (redakcji) pozycji; zostaje bez zmian przy ponownym sprawdzeniu.
- `law_as_of` – stan prawa: data `as_of` wydania aktów, z którym rekord porównano (walidacja partii wymaga daty wydania).
- `source_checked` – dzień, w którym brzmienie rekordu (cytaty, jednostki, sprawdzone brzmienie aktów) sprawdzono ponownie ze źródłem, czyli z tym wydaniem aktów. Wymagane; nie wcześniejsze niż `analysed` ani `law_as_of`. Wpisuje je `to_public` przy `assemble` albo `findings_candidate publish` (dzień walidacji całego zestawu z wydaniem; `--source-checked` powtarza dzień wcześniejszego przebiegu, gdy przejrzana lista akceptacji obejmuje tamte rekordy, bo data należy do zatwierdzonej treści). Gdy brzmienie się zmieniło albo pojawiła się niepewność, rekord wraca do przeglądu, a nie dostaje nowej daty.
- `reported` (daty raportu źródła, pusta w serii `editorial`) i `about` (daty, których dotyczy problem) jak dotąd.

Reguły między polami:

- Seria `editorial` (tylko rekord wewnętrzny, `check_internal`) to opracowania napisane od nowa, w tym pozycje odkryte w orzecznictwie. Nie ma `dates.reported`, `source_ref`, `source_refs` ani `also_in`. `case_law_analysis` jest dozwolone tylko w tej serii, więc numer pozycji źródłowej z materiałem sądowym nigdy nie trafia do paczki. Rekord publiczny nie ma serii ani metody odkrycia, więc te reguły sprawdza się przed `to_public`. Mapa ID na klucze inwentarza leży wyłącznie w prywatnym katalogu przeglądu; budowniczy, `verify_db` i `package build` jej nie czytają.
- Klasa 2: `verification_type` = `interpretation`, co najmniej dwa różne `alternative_readings` (różne po ujednoliceniu wielkości liter i znaków) i niepusty `counter_argument`, więc hipoteza sama pokazuje, że jest otwarta. Typ `interpretation` jest dozwolony tylko w klasie 2. W regułach wewnętrznych (2) obowiązuje dodatkowo `status` `needs_review` albo `disputed`.
- Każde ELI z `eli` i `provisions` występuje w `acts_checked` i ma odnośnik ELI w `sources`.
- Tekst sprawdzany z wydaniem (`ActTexts`, normalizacja `tools.findings.normalize` i `loose`): każdy akt jest w wydaniu, każdy `unit_id`, `fragment_id`, `unit_ids` i `unit_candidates` istnieje, każdy cytat jest dosłownym tekstem aktu (`exact` musi być dokładne) w wskazanych jednostkach, a każdy fragment w cudzysłowie „…” lub "…" w prozie występuje w tekście lub tytule aktów rekordu.

Każdy tekst, także zagnieżdżony, przechodzi skaner. W każdym polu, również w cytatach, blokują: sygnatury, SAOS, CBOSA, portale orzeczeń i numery LEX/Legalis, ścieżki domowe i bezwzględne, nazwy plików (`.md`, `.json`, `.jsonl`, `.sqlite`, `.py`, `.csv`, `.log`, `.txt`), adresy e-mail, linki spoza portali prawnych, oznaczenie `D9` oraz autor i adres repozytorium z `tools/project.json` (dozwolone tylko w meta). W prozie poza cytatami blokują ponadto: nazwy sądów (z miejscowością), słowa sygn. i judykat, daty i strony sprawy, inicjały osób oraz uzasadnienie inne niż „uzasadnienie (do) projektu”. Trybunał Konstytucyjny i słowo wyrok przechodzą tylko z adresem publikacji (Dz. U., M.P., `DU/…`, eli.gov.pl), czyli jako akt w Dzienniku Ustaw. „Analiza orzecznictwa” jako ogólna metoda przechodzi. Skaner oparty na wyrażeniach regularnych nie gwarantuje anonimowości. Zastępuje go przegląd redakcyjny P03 (`tools/findings_editorial.py`, kontrola kopiowania tekstu raportu). Przepuszcza tylko to, co przegląd już dopuścił. Fałszywe trafienia trzeba przeredagować albo zmienić reguły w nowej wersji.

**(b) Lista akceptacji, JSON:**

```json
{"schema": "lexscope-public-findings-approvals-1",
 "approved": [{"id": "fd-…", "content_sha256": "…",
   "rules_version": "public-findings-rules-3",
   "acts_release": {"units.sqlite": "SHA-256", "acts.sqlite": "SHA-256"},
   "review": {"type": "agent_editorial", "by": "…", "at": "2026-12-16", "note": "…"}}]}
```

- `content_sha256` to SHA-256 kanonicznego JSON całego rekordu publicznego (`json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=False)`, `tools.public_findings.content_sha256`). Każda zmiana treści, wersji reguł albo aktów unieważnia akceptację. Pozycja ma dokładnie pola z przykładu (`note` tylko w `review`); inne klucze, także dawne `source_revision`, są odrzucane.
- `review.type`: `agent_editorial` (redakcja agenta, bez akceptacji człowieka), `human_editorial`, `human_legal`. Nie ma wartości domyślnej. `draft-approvals` wymaga `--review-type` i wpisuje go do każdej pozycji. Szkic nie jest decyzją: przegląd usuwa z niego pozycje niezatwierdzone. Rodzaj przeglądu zostaje na prywatnej liście akceptacji (i w wyniku `build` dla wywołującego); plik publiczny go nie zawiera, a `approvals_sha256` liczy się z par (ID, skrót treści).
- Pozycje listy bez rekordu są zgłaszane jako `unused_approvals`. Rekord bez pozycji przerywa budowę.

Brak listy, nieznana wersja reguł, rekord bez decyzji, niezgodny skrót lub akty, pole spoza zestawu albo trafienie skanera przerywa budowę. Plik wyjściowy wtedy nie powstaje. Nie powstaje też plik tymczasowy.

### Plik wyjściowy (`lexscope-public-findings-1`)

Nowy SQLite: tabele `meta` (dokładnie klucze `schema`, `builder`, `rules_version`, `records`, `approvals_sha256`, `acts`, `units_sha256`, `release`, `as_of`, `summary`, `label`, `disclaimer`, `note`, `licence`, `attribution`), `findings` (pola rekordu i `content_sha256`; bez `status` i `review_type`) i `links` (P04, niżej), indeksy `f_eli`, `f_unit`, `f_type` (typ weryfikacji), `l_unit`, `l_fragment` zbudowane z oczyszczonych wierszy. `meta.label` to „Wykryte przez AI”, `meta.disclaimer` wspólna informacja, `meta.note` ją powtarza i nie twierdzi, że rekordy sprawdził człowiek albo prawnik; `meta.summary` nie liczy statusów, przeglądów, serii ani metod odkrycia. FTS nie ma (uzasadnienie w P04). Nagłówek ma `application_id` 0x4C585046 i `user_version` 3 (1 to reguły 2 z kolumnami `status` i `review_type`, 2 to reguły 3 z kolumnami `series` i `discovery_method`; obie odrzucane), tryb dziennika DELETE, bez WAL. Po zapisie `VACUUM` tego nowego pliku, więc bez wolnych stron. Nie ma historii, wystąpień, par „możliwe, że to samo”, ocen ani przebiegów importu.

`verify_db(path, approvals=None, acts=None)` sprawdza: zwykły plik bez dowiązania, brak `-wal`, `-shm`, `-journal`, nagłówek i znacznik budowniczego, `integrity_check`, `freelist_count = 0`, dokładny `sqlite_master` (tabele, indeksy, SQL), dokładne klucze meta, `meta.label` i `meta.disclaimer` równe stałym, każdy wiersz ponownie według reguł (także zagnieżdżony JSON), skrót treści każdego wiersza, `approvals_sha256`, surowe bajty pliku bez sygnatur, SAOS i ścieżek domowych. Z listą akceptacji każdy wiersz musi mieć zgodną decyzję. Z aktami plik musi być z nimi związany. `meta.licence` (`licence_id`, `licence_url`, `licence_scope`) i `meta.attribution` są wypełniane przy budowie z `tools/project.json` (`tools.project.data_licence`); weryfikacja sprawdza ich obecność i kształt, nie równość z bieżącą konfiguracją. `tools.findings` pokazuje je w podsumowaniu i przy każdym znalezisku.

### Redakcja P03 (`tools/findings_editorial.py`)

Narzędzie wydawcy do redakcji kandydatów z inwentarza P02. Pracuje wyłącznie w prywatnym, nieśledzonym katalogu przeglądu (pakiety, mapa losowych ID, decyzje, rekordy robocze) i w wydaniu aktów tylko do odczytu. Nie czyta baz orzeczeń. Testy: test_findings_editorial.py (fikcyjne raporty i fikcyjny sąd).

```sh
P=.venv/bin/python; RUN=KATALOG_INWENTARZA; R=data/releases/RELEASE
$P -m tools.findings_editorial packets  --run "$RUN" --release "$R" [--batch-size 38] [--series D6] [--only KLUCZ] [--batch NAZWA]
$P -m tools.findings_editorial unit     --release "$R" --eli DU/RRRR/N [--label "Art. 1"] [--grep TEKST] [--json]
$P -m tools.findings_editorial quote    --release "$R" --eli DU/RRRR/N "dokładny tekst"
$P -m tools.findings_editorial validate --run "$RUN" --release "$R" --batch NAZWA
$P -m tools.findings_editorial assemble --run "$RUN" --release "$R"
$P -m tools.findings_editorial draft-approvals --run "$RUN" --release "$R" --by NAZWA
```

- `packets` dzieli oczekujące pozycje na partie (rodziny duplikatów i agregatów razem), przypisuje losowe ID i pomija klucze już rozpisane lub rozstrzygnięte. Pakiet zawiera sekcje raportu ze sprawdzoną sumą, przepisy z wydania z flagami jednostek, relacje aktu i szkielet rekordu.
- Decyzja dla każdego kandydata: `public` (klasa 1 lub 2), `merged`, `private_review` (klasa 3), `rejected`, `pending`, z kodem powodu i stanem aktualnego brzmienia.
- `validate` sprawdza decyzje, rekordy wewnętrzne według reguł 2 (`check_internal`, ze statusem) z tekstem wydania, serię `editorial` dla pozycji z materiałem sądowym, zgodność rewizji, daty prawa i kategorii wersji oraz kopiowanie tekstu raportu (wspólne frazy 8 słów, 6 dla materiału sądowego; ostrzeżenie od 5).
- `assemble` łączy poprawne partie, zamienia rekordy na publiczne (`to_public`, reguły 3, `source_checked` = dzień złożenia) w `review/records.jsonl`, statusy wewnętrzne, serie i metody odkrycia zapisuje osobno w prywatnym `review/records.private.jsonl`, do tego decyzje, prywatną listę do przeglądu i liczniki per seria. `draft-approvals` zapisuje szkic z typem `agent_editorial`; to nie jest akceptacja człowieka.
- Czytnik (`tools.findings`) opisuje rekordy publiczne według reguł 3 (P04 i S03, niżej). `collect` (używane przez `assemble` i P04) waliduje partie w pamięci; tylko `assemble` i `validate` zapisują w katalogu przeglądu.

### Pakowanie i instalacja

- `package build --component findings` bez `--public-findings` i `--approvals` odmawia (kod 3). `findings.sqlite` z katalogu wydania nie jest plikiem paczki. Podany plik jest kopiowany do katalogu tymczasowego, sprawdzany z listą akceptacji i aktami tego wydania i pakowany z tej samej kopii. Odmowa następuje przed utworzeniem archiwum. Manifest dostaje `compat.public_findings` (`schema`, `rules_version`, `records`, `approvals_sha256`).
- Instalacja sprawdza ponownie w stagingu: payload to dokładnie `findings.sqlite`, `verify_db` i zgodność z `compat.public_findings`. Paczka bez tego znacznika jest odrzucana. Paczka różnicowa przechodzi tę samą kontrolę na pliku przeniesionym z poprzedniej wersji.
- Starsze zainstalowane znaleziska bez znacznika publicznego nie wchodzą do nowego zestawu. Instalacja innej paczki usuwa je z aktywnego zestawu z ostrzeżeniem, a `compose` (także `setup --repair`) odmawia. Nowa paczka znalezisk zastępuje stary plik. Złożone wydanie zawiera tylko pliki z manifestów, więc `findings-checks.sqlite` ani inne stare pliki nie przechodzą.
- Licencja paczki: CC BY 4.0 w zakresie praw autora (decyzja 16.12.2026, SOURCES.md), z oznaczeniem z `tools/project.json` w manifeście (`attribution`) i w `LICENSES/findings.md`. Licencja nie zastępuje listy akceptacji: rekord bez zatwierdzenia redakcyjnego i oceny prywatności nie trafia do pliku.
- `release export` blokuje każdą bazę znalezisk w drzewie kodu, roboczą lub publiczną, także w zagnieżdżonym archiwum (`findings_database`). `--allow-unreleasable` dotyczy tylko licencji i tego nie wyłącza.
- CLI, MCP i WWW czytają plik publiczny tymi samymi funkcjami (`tools.findings`). Brakujące tabele dają puste `history`, `occurrences` i `possibly_same`. W podsumowaniu `raw_occurrences` równa się liczbie rekordów.

## Gotowa paczka znalezisk (P04)

### Powiązania przepis ↔ znalezisko (`links`)

Budowniczy wylicza z oczyszczonego rekordu i wydania aktów, do którego plik jest przypięty, jeden wiersz na każdą jednostkę wskazaną w rekordzie: `finding_id`, `seq`, `eli`, `label`, `unit_id` (jak w rekordzie: stały ID albo fragment), `fragment_id` (fragment w tym wydaniu), `link`, `via`, `same_label`. Kolejność: `unit_id` (albo `fragment_id`), `provisions[].unit_ids`, `unit_candidates`, `quotes[].unit_ids`; pierwsza wzmianka wygrywa.

- `link = direct`: rekord wskazuje dokładnie tę jednostkę. `link = candidate`: jednostka z `unit_candidates` albo jedna z kilku jednostek o tej samej etykiecie wymienionych razem w jednym przepisie lub cytacie (np. dwa art. 38a, gdy redakcja nie rozstrzygnęła). Jednostki o różnych etykietach w jednym przepisie są bezpośrednie.
- `same_label` liczy jednostki aktu o tej etykiecie w wydaniu, więc powtórzony numer jest widoczny także przy powiązaniu bezpośrednim („1 z 2 jednostek Art. 38a”).
- `fragment_id` działa bez identity.sqlite. Podstawowa instalacja (akty i znaleziska) nie ma paczki history, więc stały unit_id sam by się nie rozwiązał. Czytnik szuka po stałym ID albo fragmencie; Explorer rozwiązuje stały ID przez `links`, gdy identity brak.
- `verify_db` sprawdza bez aktów zgodność `(seq, unit_id, via)` z rekordem, kształt i etykiety (skaner twardych znaczników); z wydaniem (`release=`, przy budowie i `package build`) przelicza każdy wiersz. Zmieniony rodzaj powiązania przechodzi kontrolę kształtu, ale nie pakowanie.

Interfejsy: lista per jednostka (`findings --unit`, `/api/findings?unit=`, MCP `list_findings(unit_id=…)`, `explore`) ma przy każdej pozycji `link`, `link_via`, `same_label`. Karta znaleziska (`finding`, `/api/finding`, `get_finding`) ma `release_units` (każda jednostka z `status` w tym wydaniu, `link`, `via`, `same_label`) i `ambiguous` (powiązania kandydujące). Pole rekordu `provisions` zostaje bez zmian.

### Wyszukiwanie i opis

`--query` (CLI), `q` (`/api/findings`) i `query` (MCP) szukają słów bez polskich znaków jako podciągów we wszystkich publicznych polach tekstowych: tytuł, przepis, etykieta, akt, ELI, ID, opis problemu (`claim`), porównanie (`detail`), konsekwencja, kontrargument, sposób weryfikacji, alternatywne odczytania, zastrzeżenia. Wszystkie słowa muszą wystąpić. Wyniki są uporządkowane według wag pól (`tools.findings.SEARCH_FIELDS`), a każdy ma `match`: `field`, `excerpt` (dosłowny fragment tego pola) i `text` (fragment z wielokropkami). Metadane (rewizja źródeł, rodzaj powiązania) nie są przeszukiwane.

Bez FTS5, z wyboru: katalog ma setki rekordów (kilka MB), więc pełny przegląd przez `instr` trwa milisekundy. FTS5 dodałby tabele cieni, których SQL zależy od wersji modułu SQLite u użytkownika, a zamknięty schemat sprawdzany przy instalacji musiałby je dopuszczać. Nie ma indeksu, który mógłby się zestarzeć po wycofaniu rekordu, a fragment w wyniku pochodzi zawsze z odczytanego publicznego pola. Przy dziesiątkach tysięcy rekordów trzeba by to rozważyć ponownie.

Czytnik pokazuje rekord publiczny w całości: opis problemu, porównanie przepisów, konsekwencję, kontrargument, alternatywne odczytania, sposób weryfikacji, sprawdzone brzmienie aktów, przepisy w wydaniu (z niejednoznacznością), cytaty, dowody, zastrzeżenia, daty, źródła, licencję i oznaczenie. Każdy rekord ma `public_label` = „Wykryte przez AI” (pole `label` rekordu to nadal etykieta przepisu, np. „Art. 38a”), karta znaleziska ma `disclaimer`, lista (`findings`, `list_findings`) ma `label` i `disclaimer` na górnym poziomie, a `summary` pliku publicznego `label`, `disclaimer`, klasy, `links`, reguły, akty i licencję. Statusów, `status_label`, `review_type`, `review_label`, liczników przeglądu, serii, metod odkrycia ani faset statusu i serii nie ma; filtr statusu albo serii dla pliku publicznego kończy się błędem. Opisowa etykieta: klasa (`CLASS_LABELS`); etykiety serii (`SERIES_LABELS`) zostają dla roboczego pliku importu. `model.assessment` to etykieta, wspólna informacja i klasa. `model.lean_scope` rekordu publicznego (opracowanie napisane od nowa albo hipoteza) mówi wprost, że to nie wynik Lean, bo zakres Lean serii źródłowej nie jest publikowany, a `note` przy każdym zakresie, że test w Lean nie potwierdza wady prawnej; `model.reproduction` bierze `how_to_verify`, dowody rekordu i trzy daty (`analysed`, `law_as_of`, `source_checked`), nigdy metody ani plików serii źródłowej.

### Jedno polecenie

```sh
P=.venv/bin/python; RUN=data/candidates/cleanup/RUN; R=KATALOG_WYDANIA_AKTÓW
$P -m tools.findings_candidate publish --run "$RUN" --release "$R" --batch pilot [--batch …] --by NAZWA \
    [--approvals PRZEJRZANA.json] [--out-root KATALOG] [--version V] [--sign-key DEV.pem] \
    [--source-checked RRRR-MM-DD] [--no-prove]
```

Kroki: walidacja wskazanych partii w pamięci (nic nie jest zapisywane w `RUN/review`), konwersja na rekordy publiczne (`to_public`, `source_checked` = dzień przebiegu albo `--source-checked`), akceptacje (podana lista; rekordy spoza niej są pominięte i wymienione, tak wycofuje się rekord; bez niej szkic `agent_editorial`), budowa pliku publicznego, paczka podpisana kluczem TESTOWYM wygenerowanym na ten przebieg (część prywatna nie trafia do wyniku; klucz produkcyjny jest odrzucany), raport. Wynik trafia do nowego katalogu `<out-root>/<czas UTC>/` (domyślnie `RUN/p04/`): `build/records.jsonl`, `build/approvals.json`, `findings/public-findings.sqlite`, `package/findings-<wersja>.tar`, `report.json`, `REPORT.md`.

Raport (prywatny, poza paczką): stan, partie, `source_checked`, liczby według serii, klasy, metody odkrycia, statusu wewnętrznego, typu weryfikacji i przeglądu, akceptacje (źródło, pominięte, nieużyte), powiązania (liczby, niejednoznaczne, bezpośrednie przy powtórzonym numerze, bez powiązania, bez głównej jednostki), martwe linki (dozwolone hosty, ELI w wydaniu, fragmenty w wydaniu), wydanie aktów (nazwa, sumy, data, zakres), paczka (suma, key_id, klucz testowy), licencja, ograniczenia i dowód instalacji. Bez ścieżek bezwzględnych.

Dowód (domyślnie, `--no-prove` pomija): w tymczasowym katalogu wewnątrz wyniku, usuwanym na końcu, powstaje paczka aktów tego samego wydania. `lexscope setup --profile basic --dev --dev-trust-key …` instaluje akty i znaleziska z pustym HOME. Następnie `probe` w osobnym procesie z hakiem audytu odczytuje każdy rekord przez CLI (w procesie), `/api` (`Viewer.route`) i MCP (`build_server`). Hak blokuje i zgłasza każde połączenie sieciowe i każde otwarcie pliku w `RUN/review`, `RUN/inventory` i drzewach wyników z manifestu inwentarza. `probe` porównuje pełny tekst z rekordami i szuka każdego rekordu słowami tytułu. Sprawdza, że każdy fragment wyniku jest dosłowną częścią publicznego pola tego rekordu, a każde powiązanie otwiera jednostkę. Potem jeden rekord jest wycofany: zostaje zbudowany plik bez jego akceptacji i zainstalowana aktualizacja (`package install`). Nowe aktywne wydanie ma tylko nowy `findings.sqlite`, bez innych plików znalezisk. Drugi `probe` sprawdza, że rekordu nie ma w karcie, wyszukiwaniu, listach per jednostka ani w `links`.

Testy: test_findings_candidate.py (fikcyjne rekordy na syntetycznym wydaniu; przebieg na prawdziwych partiach tylko z `LEXSCOPE_P04_RUN` i `LEXSCOPE_P04_RELEASE`).

## Ograniczenia

- Importer odczytuje układ plików z grudnia 2026 r. Inny układ trafi do `unparsed`.
- Akt ustalony z nazwy (`alias`, `title`) ma zastrzeżenie. Część pozycji zostaje bez ELI.
- Cytaty z nagłówków bywają odmienione lub skrócone, więc część daje `not_found` lub `partial`.
- Dla D3 z kilkoma przepisami odsyłającymi rekord wskazuje pierwszy, pozostałe są w `act_refs`.
- Pozycje „słabsze” i obserwacje z sekcji bez numerów nie są importowane.
