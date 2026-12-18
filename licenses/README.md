# Szablony informacji o licencjach paczek

`tools/packages.py` dołącza do każdej paczki katalog `LICENSES/` obok manifestu. Plik
`<składnik>.md` powstaje z szablonu w tym katalogu: na początku dostaje dane paczki (składnik,
wersja, data budowy, wydanie źródłowe, stan na dzień). Pozostałe pliki są kopiowane bez zmian:
`NOTICE` i `SOURCES.md` do każdej paczki, `LICENSE` do paczki kodu, `Apache-2.0.txt`
(kanoniczny tekst z apache.org, SHA-256 cfc7749b…d30) do paczki modelu. Bloki `<!-- project:… -->` w `NOTICE`, `SOURCES.md` i
szablonach `acts`, `history`, `vectors`, `findings` są przy budowie paczki renderowane
z `tools/project.json` (nazwa projektu, autor, adres do oznaczenia CC BY 4.0); w repozytorium
odświeża je `.venv/bin/python -m tools.project sync`. Opis: [SOURCES.md](../SOURCES.md).
