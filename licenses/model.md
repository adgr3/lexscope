## Paczka modelu (model): licencja i pochodzenie

**Zakres.** `model/encoder.onnx` (eksport ONNX wag), `model/tokenizer.json` (plik upstream)
i opcjonalnie `model/lexscope-model.json` (opis modelu dla LexScope).

**Źródło.** sdadas/mmlw-e5-small z Hugging Face (https://huggingface.co/sdadas/mmlw-e5-small),
rewizja w `compat.model_space.revision`, autor: Sławomir Dadas i współautorzy (PIRB,
LREC-COLING 2024). Model zainicjowano z intfloat/multilingual-e5-small
(https://huggingface.co/intfloat/multilingual-e5-small).

**Prawa.**
- Karta sdadas/mmlw-e5-small deklaruje `license: apache-2.0`. Tekst licencji jest w
  `Apache-2.0.txt` obok tego pliku. W repozytorium modelu nie ma pliku LICENSE ani NOTICE
  (lista plików w API Hugging Face, 16.12.2026).
- Karta modelu bazowego deklaruje `license: mit`, bez pliku z informacją o prawach.
- Warunki danych treningowych (60 mln par polsko-angielskich, destylacja z modeli BGE) nie są
  znane.

**Decyzja wydawcy.** LexScope **nie rozpowszechnia** wag ani eksportu ONNX
(`licence_status: local_only`). Ta paczka służy do przeniesienia modelu między Twoimi
komputerami. Publicznie pobierz model u źródła (MODEL.md). Bez modelu działa wyszukiwanie FTS5.

**Zmiany.** `encoder.onnx` to eksport wag do ONNX przez `tools/convert_model.py`; tokenizer bez
zmian. Zmianę tę wskazujemy zgodnie z sekcją 4(b) Apache-2.0.

**Dalsze udostępnianie.** Jeśli mimo to udostępniasz te pliki, dołącz `Apache-2.0.txt`, wskaż
zmiany i zachowaj oznaczenie autorów modelu i modelu bazowego.
