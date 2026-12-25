# Labelled texts

Free to use under the MIT licence of this repository.

**`meaning_pairs.tsv`**: 42 English texts of an online shop. For each of Hindi, Tamil and Bengali there is a correct translation (`hi_same`) and one that says something else (`hi_changed`), 252 pairs in all. The wrong ones are mistakes that matter in a shop: a changed number, a missing "not", "saved" for "spent", or another action.

**`glossary_queries.tsv`**: 24 shop terms, each with three texts that mean the same in other words, or with a typing mistake. Used to score the glossary search.

**As a dataset:** [on Hugging Face](https://huggingface.co/datasets/rishabhptdr/bharatready-benchmark). `uv run bharatready-share drafts` writes these pairs and all planted layout bugs as CSV files with a dataset card, already split into `validation` and `test`.

**Limits.** The project's author wrote these texts with an AI assistant, and no native speaker has reviewed them yet. They are short, clean and all about shopping. Half of the English texts are kept for the final score. The loaders in `bharatready_evals.meaning` decide which half, so please use the same split when comparing.
