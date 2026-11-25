"""Compare two transcripts of the same recording (for example the local engine and Google's).

    uv run shiur transcribe "lesson.MOV" --engine local
    uv run shiur transcribe "lesson.MOV" --engine google
    uv run python tools/compare_transcripts.py local.json google.json [--config config.toml]
        [--minutes 3] [--price 0.016] [--out compare.txt]

It prints, for each file: the engine, the length, the number of segments and words, the pauses of at
least 0.6 s (what the trim planner snaps its cuts to), and how often each name or term of the glossary
(`initial_prompt` of the config, or `--terms "a,b,c"`) was found; then the first minutes of both side
by side for you to judge, and the cost of the Google run when `--price` (per minute) is given.
Nothing is sent anywhere.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


def load(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def words(data: dict) -> list[dict]:
    return [w for s in data["segments"] for w in s.get("words", [])]


def full_text(data: dict) -> str:
    return " ".join(s.get("text", "") for s in data["segments"])


def pauses(data: dict, min_s: float = 0.6) -> int:
    ws = words(data)
    return sum(1 for a, b in zip(ws, ws[1:]) if b["start"] - a["end"] >= min_s)


def term_counts(text: str, terms: list[str]) -> dict[str, int]:
    return {t: len(re.findall(re.escape(t), text)) for t in terms}


def first_minutes(data: dict, minutes: float) -> str:
    limit = minutes * 60
    return " ".join(s["text"] for s in data["segments"] if s["start"] < limit)


def glossary(prompt: str) -> list[str]:
    seen: dict[str, None] = {}
    for part in re.split(r"[,;\n،]+", prompt or ""):
        clean = part.strip().strip(".").strip()
        if clean:
            seen.setdefault(clean, None)
    return list(seen)


def describe(label: str, data: dict) -> list[str]:
    ws = words(data)
    return [
        f"{label}: engine {data.get('engine', 'local')}, model {data.get('model', '?')}",
        f"  length {data['duration'] / 60:.1f} min, {len(data['segments'])} segments, {len(ws)} words, "
        f"{pauses(data)} pauses of 0.6 s or more",
    ]


def report(a: dict, b: dict, terms: list[str], minutes: float, price: float | None) -> list[str]:
    out = [*describe("A", a), *describe("B", b), ""]
    if terms:
        ca, cb = term_counts(full_text(a), terms), term_counts(full_text(b), terms)
        out.append(f"names and terms (found in A / found in B), {len(terms)} in the glossary:")
        out += [f"  {t}: {ca[t]} / {cb[t]}" for t in terms]
        out.append(f"  total: {sum(ca.values())} / {sum(cb.values())}")
        out.append("")
    if price is not None:
        out.append(f"cost at {price} per minute: {max(a['duration'], b['duration']) / 60 * price:.2f} (the cloud run only)")
        out.append("")
    out += [f"--- the first {minutes:g} minutes, A ---", first_minutes(a, minutes), "",
            f"--- the first {minutes:g} minutes, B ---", first_minutes(b, minutes)]
    return out


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("a", type=Path, help="first transcript.json (A)")
    parser.add_argument("b", type=Path, help="second transcript.json (B)")
    parser.add_argument("--config", type=Path, help="config.toml: its initial_prompt is the glossary")
    parser.add_argument("--terms", default="", help="comma-separated names and terms (instead of the config's glossary)")
    parser.add_argument("--minutes", type=float, default=3.0, help="how much of the start to print side by side")
    parser.add_argument("--price", type=float, help="the Google price per audio minute, to print the cost")
    parser.add_argument("--out", type=Path, help="also save the report to this file (UTF-8)")
    args = parser.parse_args()

    terms = glossary(args.terms)
    if not terms and args.config:
        from shiur.config import load_config

        terms = glossary(load_config(args.config).transcribe.initial_prompt)
    lines = report(load(args.a), load(args.b), terms, args.minutes, args.price)
    print("\n".join(lines))
    if args.out:
        args.out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
