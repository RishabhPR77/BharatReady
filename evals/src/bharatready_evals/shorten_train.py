"""Trains the small model that shortens translations. Runs on an ordinary processor.

The start is IndicBART, which AI4Bharat trained on eleven Indian languages and English.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path
from typing import Any

from bharatready.shorten import END, Size, encode_input, load_parts

from bharatready_evals.shorten_data import FOLDER, Example, read

Limits = dict[str, tuple[float, float]]
BASE = ("ai4bharat/IndicBARTSS", "4b2669d25bc24a46ad2501c2b759451b7a4a1a26")


def batches(examples: list[Example], size: int, chance: random.Random) -> list[list[Example]]:
    """Texts of similar length together, in random order."""
    mixed = examples[:]
    chance.shuffle(mixed)
    found = []
    for start in range(0, len(mixed), size * 50):
        part = sorted(mixed[start : start + size * 50], key=lambda e: len(e.english + e.long))
        found += [part[i : i + size] for i in range(0, len(part), size)]
    chance.shuffle(found)
    return found


def cuts(examples: list[Example]) -> Limits:
    """For each language, what counts as short and as long, as a share of the English."""
    found = {}
    for lang in {e.lang for e in examples}:
        ratios = sorted(len(e.short) / len(e.english) for e in examples if e.lang == lang)
        found[lang] = ratios[len(ratios) // 3], ratios[2 * len(ratios) // 3]
    return found


def size_of(e: Example, limits: Limits) -> Size:
    ratio = len(e.short) / len(e.english)
    low, high = limits[e.lang]
    return "short" if ratio <= low else "medium" if ratio <= high else "long"


def tensors(tokenizer: Any, batch: list[Example], limits: Limits) -> dict[str, Any]:
    import torch

    def pad(rows: list[list[int]], value: int) -> Any:
        size = max(map(len, rows))
        return torch.tensor([r + [value] * (size - len(r)) for r in rows])

    inputs = [
        encode_input(tokenizer, e.english, e.long or None, e.lang, size_of(e, limits))
        for e in batch
    ]
    end = tokenizer.convert_tokens_to_ids(END)
    answers = [
        tokenizer(e.short, add_special_tokens=False, truncation=True, max_length=60).input_ids
        for e in batch
    ]
    starts = [tokenizer.convert_tokens_to_ids(f"<2{e.lang}>") for e in batch]
    padded = pad(inputs, tokenizer.pad_token_id)
    return {
        "input_ids": padded,
        "attention_mask": (padded != tokenizer.pad_token_id).long(),
        "decoder_input_ids": pad(
            [[s, *a] for s, a in zip(starts, answers, strict=True)], tokenizer.pad_token_id
        ),
        "labels": pad([[*a, end] for a in answers], -100),
    }


def loss_of(
    model: Any, tokenizer: Any, batch: list[Example], limits: Limits, smoothing: float = 0.0
) -> Any:
    import torch

    data = tensors(tokenizer, batch, limits)
    labels = data.pop("labels")
    logits = model(**data).logits
    return torch.nn.functional.cross_entropy(
        logits.flatten(0, 1), labels.flatten(), ignore_index=-100, label_smoothing=smoothing
    )


def main() -> None:
    import torch
    from transformers.optimization import Adafactor

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=FOLDER)
    parser.add_argument("--minutes", type=float, default=45, help="stop after this long")
    parser.add_argument("--batch", type=int, default=32)
    parser.add_argument("--rate", type=float, default=8e-4)
    parser.add_argument("--threads", type=int, default=6)
    parser.add_argument("--base", help="start from another model, for a trial")
    args = parser.parse_args()
    torch.manual_seed(0)
    torch.set_num_threads(args.threads)
    chance = random.Random(0)

    tokenizer, model = load_parts(args.base) if args.base else load_parts(*BASE)
    # The word table is a quarter of the model and already knows these languages.
    for part in (model.model.shared, model.model.encoder.embed_positions,
                 model.model.decoder.embed_positions):  # fmt: skip
        part.weight.requires_grad = False
    learned = [p for p in model.parameters() if p.requires_grad]
    print(f"{sum(p.numel() for p in learned) / 1e6:.0f} million numbers to train", flush=True)
    optimizer = Adafactor(learned, lr=args.rate, relative_step=False, scale_parameter=False)

    train, dev = read(args.folder, "train"), read(args.folder, "dev")
    limits = cuts(train)
    # Real pairs are few, so each one is used more often.
    train += [e for e in train if e.long] * 3
    checks = batches(dev, args.batch, random.Random(1))[:12]
    out = args.folder / "model"

    def dev_loss() -> float:
        model.eval()
        with torch.no_grad():
            values = [float(loss_of(model, tokenizer, b, limits)) for b in checks]
        model.train()
        return sum(values) / len(values)

    best, log = dev_loss(), []
    print(f"before: dev loss {best:.3f}", flush=True)
    started = saved = time.monotonic()
    limit, step, recent = args.minutes * 60, 0, []
    model.train()
    while time.monotonic() - started < limit:
        for batch in batches(train, args.batch, chance):
            share = (time.monotonic() - started) / limit
            if share >= 1:
                break
            for group in optimizer.param_groups:
                group["lr"] = args.rate * min(1, (step + 1) / 50) * max(0.05, 1 - share)
            loss = loss_of(model, tokenizer, batch, limits, smoothing=0.1)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(learned, 1.0)
            optimizer.step()
            optimizer.zero_grad(set_to_none=True)
            step += 1
            recent.append(float(loss.detach()))
            if time.monotonic() - saved > 240:
                now, saved = dev_loss(), time.monotonic()
                minutes = (saved - started) / 60
                log.append({"minute": round(minutes, 1), "step": step, "dev_loss": round(now, 4)})
                print(f"{minutes:5.1f} min, step {step}, loss {sum(recent) / len(recent):.3f}, "
                      f"dev loss {now:.3f}", flush=True)  # fmt: skip
                recent = []
                if now < best:
                    best = now
                    model.save_pretrained(out)
                    tokenizer.save_pretrained(out)
    now = dev_loss()
    print(f"end: step {step}, dev loss {now:.3f}, best before {best:.3f}", flush=True)
    if now < best:
        model.save_pretrained(out)
        tokenizer.save_pretrained(out)
    if not (out / "config.json").exists():
        raise SystemExit("Training did not improve the model, so nothing was saved.")
    log.append({"minute": args.minutes, "step": step, "dev_loss": round(now, 4)})
    (args.folder / "log.json").write_text(json.dumps(log, indent=1), "utf-8")


if __name__ == "__main__":
    main()
