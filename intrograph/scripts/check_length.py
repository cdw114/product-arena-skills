"""Use the same prose count as audit for standalone Markdown drafts."""
import argparse
import json
from pathlib import Path

import introlib as L
import quality as Q


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("draft", type=Path)
    parser.add_argument("--min", type=int, required=True)
    parser.add_argument("--max", type=int, required=True)
    parser.add_argument("--unit", choices=("words", "characters"), default="words")
    args = parser.parse_args()
    draft = L.parse_draft(args.draft.read_text(encoding="utf-8-sig"), "en")
    if not draft["paragraphs"]:
        parser.error("No prose sections recognized. Use part markers or section headings.")
    counts, failures = Q.validate_length(draft, [{"unit": args.unit, "min": args.min, "max": args.max}])
    count = counts[args.unit]
    print(json.dumps({args.unit: count, "min": args.min, "max": args.max,
                      "difference": max(args.min - count, count - args.max, 0),
                      "pass": not failures}, ensure_ascii=False))
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
