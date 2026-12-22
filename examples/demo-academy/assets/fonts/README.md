# Bundled fonts

Both fonts are SIL Open Font License 1.1 (OFL-1.1) and cover the full
Vietnamese alphabet (including Đ/đ and all tone-marked vowels) as well as the
template punctuation (`-`, `–`, `—`, `·`, `…`, curly quotes). Each licence file
is the unmodified upstream `OFL.txt`.

| Role | Family | Upstream file | Shipped file | Licence file | Source | Retrieved |
|------|--------|---------------|--------------|--------------|--------|-----------|
| `script` (student name) | Pinyon Script | `PinyonScript-Regular.ttf` | `PinyonScript-Regular.ttf` | `OFL-PinyonScript.txt` | https://github.com/google/fonts/tree/main/ofl/pinyonscript | 2026-12-22 |
| `serif` (other text) | Lora | `Lora[wght].ttf` | `Lora[wght].ttf` | `OFL-Lora.txt` | https://github.com/google/fonts/tree/main/ofl/lora | 2026-12-22 |

Direct downloads:

- https://raw.githubusercontent.com/google/fonts/main/ofl/pinyonscript/PinyonScript-Regular.ttf
- https://raw.githubusercontent.com/google/fonts/main/ofl/pinyonscript/OFL.txt
- https://raw.githubusercontent.com/google/fonts/main/ofl/lora/Lora%5Bwght%5D.ttf
- https://raw.githubusercontent.com/google/fonts/main/ofl/lora/OFL.txt

Swapping a font: pick a replacement under `ofl/<family>/` in the Google Fonts
repository, keep its upstream file name, copy its `OFL.txt` next to it, and run
the test suite — a font that does not cover the configured locale's alphabet is
rejected at boot and at render time.
