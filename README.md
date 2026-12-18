# LexScope

Lokalna wyszukiwarka polskiego prawa dla ludzi i asystentów AI. Udostępnia wiersz poleceń (CLI) i serwer MCP tylko do odczytu. Działa na Twoim komputerze, na CPU, bez kluczy API i bez kont. Po instalacji wyszukiwanie działa offline.

**Wersja 0.1.0-beta.1.** Beta do testów. Paczki danych są podpisane kluczem testowym (`signing: dev`), dopóki właściciel nie opublikuje klucza produkcyjnego ([INSTALL.md](INSTALL.md#podpis-wydania)). Przeglądarka WWW (`web`) jest eksperymentalnym prototypem i nie jest rozwijana w tej wersji.

W kopii tekstów DU/2015/2044 i DU/2015/2297 usunęliśmy dane kontaktowe z formularzy. Miejsca zmian są oznaczone. Oryginały są dostępne w [ELI 2044](https://eli.gov.pl/eli/DU/2015/2044/ogl) i [ELI 2297](https://eli.gov.pl/eli/DU/2015/2297/ogl).

Opcjonalnie możesz zbudować lokalny indeks [Qwen3 Embedding 0.6B lub 8B](MODEL.md#qwen3-embedding). Wersja podstawowa działa bez modelu.

## Instalacja

<!-- project:install -->
**Repozytorium:** https://github.com/mateuszkardas/lexscope (LexScope, kod na MIT). Wydania danych i archiwa ZIP:
https://github.com/mateuszkardas/lexscope/releases. Klon Git: `git clone https://github.com/mateuszkardas/lexscope.git lexscope`.

Prompt do wklejenia w lokalnej sesji Codexa (albo innego asystenta z dostępem do terminala):

```text
Zainstaluj LexScope z https://github.com/mateuszkardas/lexscope według pliku agents/install.md z tego
repozytorium. Najpierw pokaż plan (pobrania, miejsce na dysku, zmiany w plikach) i poczekaj
na moją zgodę. Nie uruchamiaj skryptów z sieci przez potok do powłoki. Konfigurację MCP
najpierw pokaż, zapisz ją dopiero po mojej zgodzie i nie usuwaj innych serwerów. Na koniec
sprawdź instalację pytaniem „Co mówi art. 1 Konstytucji?”.
```
<!-- /project:install -->

Zwykły czat w przeglądarce nie uruchomi lokalnego serwera MCP. Potrzebny jest klient na Twoim komputerze (Codex, Claude Desktop, Antigravity, Claude Code).

Instalacja ręczna w skrócie (szczegóły, Windows i ZIP: [INSTALL.md](INSTALL.md)):

```sh
cd lexscope
uv sync --locked
.venv/bin/python lexscope.py doctor
.venv/bin/python lexscope.py setup --release-tag v0.1.0-beta.1 --dev --dev-trust-key KLUCZ
#   kreator po polsku; KLUCZ to testowy klucz publiczny z opisu wydania; bez pytań: INSTALL.md
.venv/bin/python lexscope.py find "art. 1 Konstytucji"
.venv/bin/python lexscope.py mcp-config codex   # podgląd wpisu MCP; zapis: --write
```

Dalej: [samouczek](TUTORIAL.md), [klienci MCP](agents/clients.md), [instrukcja dla agentów](agents/install.md), [użycie](agents/usage.md).

## Co zawiera wydanie

Stan źródeł na 16 grudnia 2026 r., teksty i metadane z ELI Kancelarii Sejmu (eli.gov.pl).

| | Liczba |
|---|---:|
| Akty razem | 20 937 |
| Konstytucja i ustawy | 10 010 (Konstytucja i 10 009 ustaw) |
| Rozporządzenia | 10 927 |
| Jednostki (artykuły, paragrafy, punkty) | 326 744 |
| Zakres domyślny wyszukiwania | 14 618 aktów (Konstytucja, 3690 ustaw, 10 927 rozporządzeń) |
| Akty historyczne (`find --history`) | 6319 ustaw |
| Znaleziska „Wykryte przez AI” | 458 w tej becie, stan lokalny podaje `findings` (pole `total`) |

Ograniczenia, o których trzeba wiedzieć:

- **Tekst pochodzi z PDF.** Część dokumentów to skany odczytane przez OCR bez ręcznej weryfikacji (flaga `ocr_unverified`). Tabele, przypisy, indeksy górne i kolumny bywają spłaszczone. Narzędzie oznacza je flagami, nie poprawia tekstu na domysł.
- **Czytelny widok.** W 3826 aktach PDF ma błędne kodowanie czcionki (np. `∏` zamiast `ł`). `unit` i `get_unit` pokazują domyślnie widok z polskimi znakami tej samej długości. Oryginał zwraca `unit --raw` (w MCP `raw: true`).
- **Braki.** Akty bez odczytanego tekstu nie weszły do wydania, np. DU/1938/479 (PDF ucięty w obu źródłach). Pełna historia rozporządzeń nie jest w tej wersji objęta.
- **Statusy ELI** („obowiązujący”, „uchylony” itd.) to metadane rejestru, nie ocena obowiązywania przepisu na dany dzień. Narzędzie nie dowodzi, że brzmienie obowiązuje.
- **Brak gwarancji kompletności i aktualności.** Przed użyciem cytatu sprawdź go w oficjalnym źródle. Każdy wynik ma link do eli.gov.pl.

Liczba ok. 2,7 mln rekordów orzeczeń, podawana we wcześniejszych opisach projektu, dotyczy prac badawczych autora. Nie jest częścią wydania. Orzeczeń nie rozpowszechniamy w żadnej postaci.

## Rozmiary

Rozmiar transferu i rozmiar po instalacji to różne liczby. Indeks wyszukiwania (FTS5) powstaje na Twoim komputerze.

| Część | Pobranie | Na dysku |
|---|---:|---:|
| Python (zarządzany przez uv) i zależności | ok. 100 MB + kilkadziesiąt MB | podobnie |
| Akty, format lite-1 (wymagane) | ok. 191 MB | ok. 1,6 GB po instalacji; budowa indeksu ok. 40 s |
| Znaleziska (wymagane w profilu basic) | ok. 0,5 MB | ok. 2,7 MB |
| Historia: obwieszczenia i odesłania (opcjonalna) | rozmiar w planie `setup --dry-run` | jw. |
| Model `sdadas/mmlw-e5-small` (opcjonalny, wyszukiwanie semantyczne) | ok. 488 MB od producenta | ok. 958 MB |
| JuDDGES `pl-nsa`, orzeczenia NSA (opcjonalne, eksperymentalne) | ok. 31 GB z Hugging Face | znacznie więcej, szacunek w planie |

Model i orzeczenia pobierasz bezpośrednio od ich producentów, po jawnej zgodzie ([INSTALL.md](INSTALL.md#opcjonalne-dodatki)). JuDDGES nie jest częścią wydania LexScope i nigdy go nie publikujemy.

## Znaleziska AI

Paczka zawiera kilkaset opisów możliwych usterek w aktach, np. odesłań do uchylonych przepisów albo niespójnych dat w metadanych. Każde znalezisko ma jedną etykietę **Wykryte przez AI** i wspólną informację:

> Znaleziska pochodzą z automatycznej analizy. Nie przeszły niezależnej weryfikacji prawniczej. Mogą zawierać błędy lub pomijać istotny kontekst.

Znalezisko podaje metodę, dowody, kontrargumenty i odsyłacz do przepisu w wydaniu (`findings`, `finding ID`, w MCP `list_findings`, `get_finding`).

## Licencje i pochodzenie

| Część | Warunki |
|---|---|
| Kod, testy, dokumentacja | MIT ([LICENSE](LICENSE)) |
| Własne opracowania danych (struktura bazy, podział na jednostki, indeksy, relacje, historia, wektory) i znaleziska | CC BY 4.0 w zakresie praw przysługujących autorowi |
| Teksty aktów normatywnych i dokumenty urzędowe | nie są przedmiotem prawa autorskiego (art. 4 ustawy o prawie autorskim), licencja ich nie obejmuje |
| Próbka Konstytucji w `sample/` | materiał Lexifiny na CC0 1.0 ([sample/README.md](sample/README.md)) |
| Model MMLW | Apache-2.0 według karty modelu; nie rozpowszechniamy go |
| JuDDGES | według warunków zbioru (karta: CC BY 4.0 dla opracowania), pobierasz go sam |
| Zależności Pythona | licencje autorów, instaluje je `uv sync` |

<!-- project:attribution -->
**Oznaczenie autorstwa opracowań na CC BY 4.0:** LexScope, Mateusz Kardas, https://github.com/mateuszkardas/lexscope, CC BY 4.0
([Creative Commons Uznanie autorstwa 4.0 Międzynarodowe (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/deed.pl)). Wskaż ten adres i to, czy zmieniłeś materiał. Nazwa projektu,
autor i adres pochodzą z `tools/project.json`.
<!-- /project:attribution -->

Każda paczka ma katalog `LICENSES/` z zakresem, źródłem, datą i wymaganymi oznaczeniami. Pełna macierz: [SOURCES.md](SOURCES.md), skrót: [NOTICE](NOTICE).

## Prywatność

LexScope nie wysyła Twoich zapytań nigdzie i nie otwiera portu sieciowego. Sieć jest potrzebna tylko do instalacji, aktualizacji, opcjonalnego modelu i JuDDGES oraz do `eli-source --online`. Asystent AI wysyła jednak treść rozmowy i wyniki narzędzi (fragmenty przepisów, znaleziska) do swojego dostawcy modelu, według jego zasad.

## Dokumentacja

[INSTALL.md](INSTALL.md) · [TUTORIAL.md](TUTORIAL.md) · [MCP.md](MCP.md) · [SETUP.md](SETUP.md) · [PACKAGES.md](PACKAGES.md) · [FINDINGS.md](FINDINGS.md) · [MODEL.md](MODEL.md) · [JUDGMENTS.md](JUDGMENTS.md) · [SOURCES.md](SOURCES.md)

Próbka w `sample/` (preambuła i 243 artykuły Konstytucji) służy do testów bez pobierania danych: `lexscope.py index`, potem `search` i `get` ([sample/README.md](sample/README.md)).
