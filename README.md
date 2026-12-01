# DeepL Glossary Check

Written guide: [How to Choose Terms for a DeepL Glossary](https://www.linguist-coder.com/2026/12/how-to-choose-terms-deepl-glossary.html) · Video: [Which Terms Belong in a DeepL Glossary? I Tested Two Lists](https://youtu.be/pD3gmGsE0GE)

Python scripts that build two DeepL glossaries from aligned English and German text and measure what each one changes. One glossary holds the most frequent terms. The other holds terms whose usual translation DeepL often did not produce, with terms that clash with longer phrases left out. Each test set is translated without a glossary three times and with each glossary twice, so you can compare a glossary's effect with the run-to-run variation of DeepL itself.

## Requirements

- Python 3 (standard library only for `glossary_eval.py`)
- [DuckDB](https://duckdb.org/) for `tools/fetch_off.py` (`pip install duckdb`)
- A DeepL API key. Put it in a text file and set `DEEPL_KEY_FILE` to that file's path. Free keys (ending in `:fx`) use the free API endpoint.

## Run

```bash
python tools/fetch_off.py data/off_en_de.jsonl 4000
python glossary_eval.py prep  data/off_en_de.jsonl work
python glossary_eval.py terms work
python glossary_eval.py gate  work
python glossary_eval.py test  work            # set A: --start 0 (default)
python glossary_eval.py report work
```

For a second test set, copy `work` to a new folder and run `test` with `--start 150`, then `report`.

What each step does:

- `prep` keeps products whose English and German ingredient lists split into the same number of items, and splits them into build and test products by the first listed brand.
- `terms` finds terms used at least 8 times in the build products and marks those with one translation in at least 75% of uses as stable.
- `gate` translates up to 200 build products without a glossary. It writes `glossary_freq.json` (the 40 most frequent stable terms) and `glossary_gated.json` (stable terms seen in at least 3 of those products whose usual translation appeared in under 80% of the outputs, minus terms that clash with longer phrases or are two terms run together). The written guide calls the second one the effect glossary.
- `test` translates 150 test products: no glossary three times (`base`, `base2`, `base3`), then each glossary twice (`gated`, `gated2`, `freq`, `freq2`). Glossaries are created for the run and deleted afterwards.
- `report` scores products where every run returned the same number of ingredients as the German reference. Ingredients are paired in order and compared without case, numbers or some punctuation. It writes `report.json` with totals, a row per glossary entry, and the ingredients that stopped matching.

Translations are cached in `work/cache.sqlite`. Running the same step again sends nothing. The repeat runs are separate requests on purpose, so they use your character quota the first time. One set of 150 products was 30,000 to 33,000 characters per run.

`fetch_off.py` reads the current Open Food Facts export, which changes over time, so a new download will not give the same products as the results below.

## Results in this repository

`results/set-a` and `results/set-b` are the runs used in the written guide: DeepL API Free, v3 glossaries, English to German, November and December 2026. Each folder has `report.json`, the translations (`runs.json`), the test products (`test_sample.json`) and both glossaries.

Change in matching ingredients against the first run without a glossary:

| Run | Set A (1,678 ingredients) | Set B (1,686 ingredients) |
|---|---|---|
| No glossary, two repeats | −3, 0 | −1, +5 |
| `glossary_gated` (10 terms), two runs | +23, +17 | +13, +12 |
| `glossary_freq` (40 terms), two runs | −12, −16 | −16, −21 |

The reference is the German ingredient text entered by Open Food Facts volunteers. A match means agreement with that text, not a correct translation.

## One-sentence example

`tools/inside_demo.py` translates one ingredient list without a glossary and with a five-entry glossary (water, yeast, starch, sugar, salt), then deletes the glossary. It is the opening example in the video. On 1 December 2026 (DeepL API Free), "drinking water" came back as "Trinkwasser" without the glossary and "Wasser" with it.

```bash
python tools/inside_demo.py
```

## Your own data

`prep` reads one JSON object per line with `code`, `brands`, `en` and `de`, where `en` and `de` are ingredient lists in the same order. Other text (sentences, UI strings) needs a different splitter in `split_items` and different language checks in `cmd_prep`. Send only text you are allowed to send to DeepL.

## Custom scripts

Need a script for your own translation or DTP task? See [Work with me](https://www.linguist-coder.com/work-with-me.html).

## License

Code: MIT. See [LICENSE](LICENSE).

The files in `results/` contain data from [Open Food Facts](https://world.openfoodfacts.org/), made available under the [Open Database License](https://opendatacommons.org/licenses/odbl/1-0/), and DeepL translations of that data. They are shared under the same license.
