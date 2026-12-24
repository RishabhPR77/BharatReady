# Benchmark

`bharatready-bench` plants about 1,650 variants in the demo shop, in Hindi and Tamil. Some are bugs. Others only look like bugs, and flagging one counts as a false alarm.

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
- The shop's Tamil and Hindi text has not been reviewed by native speakers.
- Most groups have 10 to 80 bugs. Read the 95% range, not only the percentage.

## Run it

```
docker build -f docker/Dockerfile -t bharatready:dev .
docker run --rm --ipc=host bharatready:dev bharatready-bench --split test --out /tmp/out
```
