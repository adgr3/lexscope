# Próbka: Konstytucja RP z Lexifiny

`constitution.jsonl` to preambuła i 243 artykuły Konstytucji RP (ELI DU/1997/483, 244 wiersze)
z repozytorium [Lexifina](https://github.com/lexifina/poland-law/tree/cf278f98bd13a315ac150044866e94fc9a50bf2f/konstytucja/1997/483)
w commicie cf278f98bd13a315ac150044866e94fc9a50bf2f. Lexifina wzięła tekst z API ELI Kancelarii
Sejmu. Plik ma jeden obiekt JSON na jednostkę z polami `eli`, `unit`, `label`, `title`,
`text`, `revision` (podział na jednostki i pola dodał LexScope). Skryptu konwersji nie ma
w repozytorium, więc zgodności treści z plikiem Lexifiny nie sprawdzano automatycznie.

[SOURCE-LICENSE](SOURCE-LICENSE) to niezmieniona kopia pliku
[LICENSE Lexifiny](https://github.com/lexifina/poland-law/blob/main/LICENSE). 16.12.2026 była
bajtowo równa plikowi na gałęzi main i w commicie cf278f9 (SHA-256
b2dd022b596f030b36bd033dfca844ccfd442c4e6698a225915268343b7f9827). Zostawiamy ją bez zmian,
bo to informacja o prawach pochodząca od źródła.

**Zakres tej informacji.** Słowa „this repository” i „everything else in this repository”
odnoszą się do repozytorium Lexifiny, nie do LexScope. W tej próbce oznacza to:

- tekst Konstytucji nie jest przedmiotem prawa autorskiego (art. 4 pkt 1 ustawy o prawie
  autorskim, cytowany w SOURCE-LICENSE);
- to, co Lexifina dodała do tekstu (tabele, układ, historia), Lexifina przeznaczyła do
  domeny publicznej na CC0 1.0;
- podział na jednostki i pola dodane przez LexScope są częścią repozytorium LexScope (MIT).

CC0 z tego pliku nie obejmuje kodu, testów ani dokumentacji LexScope. Te są na licencji MIT
([LICENSE](../LICENSE)). Pełną macierz składników zawiera [SOURCES.md](../SOURCES.md).
Brzmienie przepisu sprawdź w [ELI](https://eli.gov.pl/eli/DU/1997/483/ogl).
