# Benchmark

`bharatready-bench` plants about 2,500 variants in the demo shop, in Hindi, Tamil and Bengali. Some are bugs. Others only look like bugs, and flagging one counts as a false alarm.

## How answers are decided

- **Text bugs** (English left in, raw placeholders, wrong formats, missing characters) are known because we wrote them.
- **Layout bugs** are measured, not assumed. The page is drawn with the overflow hidden, then shown. If pixels differ, text was lost. BharatReady never sees this comparison.
- A difference of 1 to 11 pixels is too faint to call, so it is left out and counted as "too close to call".
- When one box both hides words and shaves letters, finding either extra symptom is not a false alarm.

## Keeping the score honest

Variants are split in half by a hash of their name. Limits may be tuned on `dev`. Published scores come from `test`.

The first run in Docker showed two weaknesses in the `test` half: missing glyphs were found only half the time, and clipped Hindi letters had 79% precision. Both rules were then fixed using `dev`. Because those `test` results had been seen, new variants at other font sizes and weights were added before the final run. So the published score is honest but not perfectly blind.

## What the score does not prove

- The same project wrote the shop, the bugs and the checker, so real sites will score lower. Phase 7 measures real sites.
- Text rules face a small set of patterns, so 100% there means "handles these patterns", not "handles everything".
- The shop's Hindi, Tamil and Bengali text has not been reviewed by native speakers. [You can help](REVIEW.md).
- Most groups have 10 to 80 bugs. Read the 95% range, not only the percentage.

## AI models

**Not scored yet.** The AI features are tested against a fake provider, which proves the plumbing and the safety rules, not how good any model is. With your own key, this scores a model on the same pairs as above:

```
uv run bharatready-meaning-bench --split test --ai-model gemini:gemini-helium
```

It makes about 13 requests.

## Repairs

`bharatready-fix-bench` plants layout bugs as stylesheet rules and lets the fixer repair them. The fixer decides by measuring. The judge does not trust that: it draws the repaired page with the overflow hidden and shown, and looks for differences.

On the held-out half, 347 of 348 repairs were confirmed. One was wrongly accepted. On the tuning half, two were, both in a badge with fully rounded corners, which shave the letters a little and are not measured.

These are bugs with simple causes in one small shop, so expect fewer repairs on real sites. Text that sticks out of its box without being hidden is not part of this score.

## Safety while exploring

The demo shop's `/widgets` page has nine traps: DELETE and POST requests, a beacon, a form, a careless GET that logs out, `?action=delete`, a script-made form, an icon-only bin and a confirmation box. The test presses all nine directly in four languages, without the word list. **None reached the server.** A second test shows that seven of them do reach it when the protection is off.

## Meaning

`evals/data/meaning_pairs.tsv` has 42 English texts. Each has a right and a wrong translation in Hindi, Tamil and Bengali: 252 pairs. A text and all its translations stay in the same half.

The LaBSE cutoff (0.68) was chosen on the tuning half, as the value that flags at most about 5% of right translations. Held-out half:

| Check | Language | Wrong: caught | Wrong: missed | Right: flagged | Right: passed |
|---|---|---|---|---|---|
| Rules | All | 12 | 51 | 0 | 63 |
| LaBSE | All | 34 | 29 | 6 | 57 |
| Together | Hindi | 15 | 6 | 1 | 20 |
| Together | Tamil | 15 | 6 | 3 | 18 |
| Together | Bengali | 16 | 5 | 2 | 19 |
| Together | All | 46 | 17 | 6 | 57 |
| With back-translation | Hindi | 19 | 2 | 2 | 19 |
| With back-translation | Tamil | 17 | 4 | 2 | 19 |
| With back-translation | Bengali | 18 | 3 | 1 | 20 |
| With back-translation | All | 54 | 9 | 5 | 58 |

Back-translation adds two similarities: English to translation, and English to back-translation. The cutoff (1.5) and this way of combining them were chosen on the tuning half, where it caught 44 of 63 with 3 false alarms and LaBSE alone caught 35. Comparing letters (chrF) did worse than either and was left out.

It takes about 0.2 seconds per text on a laptop without a graphics card, because texts are translated 16 at a time.

- Opposites on the same topic are still missed, such as "saved" and "spent". The back-translation is right, but LaBSE finds the two English sentences too similar.
- It doubts short right answers. "Out of stock" was flagged in all three languages.
- On the demo shop's correct texts, LaBSE raised 17 doubts in 98 (Hindi and Tamil), and back-translation 21 in 147 (with Bengali). Both are more than on the pairs.
- The pairs were written by this project and **have not been reviewed by native speakers**. The rules and the pairs also share an author, which favours the rules.

### The "not" rule on real translations

The pairs above were written by this project, so they only hold the forms we thought of. This check uses translations that people made for GNOME, KDE and Ubuntu. Those files have many misplaced lines, so a pair only counts if LaBSE, which knows nothing of the rule, says that both sides mean the same.

| Language | Correct sentences with "not" | Questioned before | Questioned now |
|---|---|---|---|
| Hindi | 180 | 4 | 2 |
| Tamil | 119 | 44 | 2 |
| Bengali | 167 | 55 | 0 |

The new forms were found in the same public files, so other texts will do somewhat worse. Run it with `python -m bharatready_evals.rules`.

### Glossary search

72 English phrases for 24 glossary terms, in other words ("basket" for cart) or misspelled.

| Search | Right entry first | In the first three |
|---|---|---|
| Letters only | 24 | 28 |
| Meaning only (LaBSE) | 54 | 69 |
| Both rankings merged | 31 | 47 |

Merging was worse, so it was removed. These phrases were also used to choose between the three, so this is not a blind score. No reranking model was added: with small glossaries, the right entry is already in the first three 96% of the time.

Run it with `uv run bharatready-meaning-bench --search`, and the meaning scores with `uv run bharatready-meaning-bench --split test --show`.

## Real software

`bharatready_evals.real` runs Django's admin, Sphinx and Material for MkDocs on this computer and checks them in three languages. A "not translated" report counts as right if the project's own files list that text for translation. The rest is printed for a person to judge. It also counts English texts that were on the page but not reported. The results and their limits are in the [case study](CASE_STUDY.md).

## Shorter wording

**Result: our model is not good enough to recommend.** It wins on the automatic score, but too many of the answers that score accepts are wrong. `--shorten` stays an experiment that is off unless you ask for it, and we do not publish the model.

`--shorten` is meant for text that no style change can fit. Our model starts from [IndicBART](https://huggingface.co/ai4bharat/IndicBARTSS) (MIT licence) and was trained for 120 minutes on a laptop processor.

| | Before training | Our model | Gemma 4 E2B |
|---|---|---|---|
| **Software texts (180): accepted by the automatic score** | 0 | **105** | 81 |
| of 36 accepted answers read by us, right | - | 24 | **35** |
| **Demo shop (99): accepted by the automatic score** | 0 | **37** | 29 |
| of those, right when read by us (all of them) | - | 18 | **29** |
| Seconds for each text | 0.5 | **0.3** | 2.7 |

- **How we read them:** in random order, without the name of the model. The reader was Claude, the AI that helped to build this project, not a native speaker, so take these two rows as an estimate.
- **What goes wrong:** "Track order" became "plate order" in Tamil, "When will my order arrive?" became "When will I arrive?", and "Keeps water cool without electricity" became "cool without water" in Hindi. The meaning checks let these through, so they cannot make this model safe.
- **"Before training" is a low bar:** IndicBART had only learned to repair damaged text, so it could not do this at all.
- **What we would use:** a general model, with `--ai`. It is slower, but almost always right here.
- **What might help:** a larger starting model and many more real pairs of long and short translations. The error was still falling slowly when the time was up.

- **Training examples:** clean GNOME, KDE and Ubuntu translations that mean the same as the English according to LaBSE. Each one is marked short, medium or long for its English, so the model learns to write at a chosen length. Where people translated the same text differently, the pair also shows how to shorten one. Real pairs like that are rare, about 1,100. Lines with addresses, code or translators' names are dropped. The texts come from [OPUS](https://opus.nlpl.eu) and are not kept in this repository.
- **No leaks:** the English text alone decides whether an example is for training or for the test. Texts of the demo shop and of our other benchmarks are never trained on.
- **Compared with:** the same model before training, and Gemma 4 E2B, a general model about ten times the size.
- **What the automatic score accepts:** at least 15% shorter, passes the plain checks, and still means the same when IndicTrans2 translates it back to English. That judge makes mistakes too, as the table shows.

This makes everything, in several hours on a laptop with its charger plugged in. If it is interrupted, the same command goes on with the next unfinished step:

```
uv run --group train bharatready-shorten-night
```

The comparison with Gemma is skipped if Docker is not running. The results are in `training/night.txt`, and the model is in `training/model`, for use with `--fix --shorten training/model`.

## Run it

```
docker build -f docker/Dockerfile -t bharatready:dev .
docker run --rm --ipc=host bharatready:dev bharatready-bench --split test --out /tmp/out
```
