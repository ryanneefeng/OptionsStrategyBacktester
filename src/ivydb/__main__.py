"""Run from the repository root with python -m src.ivydb."""

import argparse
import json
from pathlib import Path

from .build import build, verify


def main():
    parser = argparse.ArgumentParser(description="Build or verify the Phase 1 SPY snapshot")
    parser.add_argument("--verify", action="store_true", help="Check local inputs and outputs only")
    parser.add_argument("--name", default="ivydb", help="Dataset folder under data/processed")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    raw = root / "data/raw"
    parent = root / "data/processed"
    dataset = parent / args.name
    if not args.name or dataset.resolve().parent != parent.resolve():
        parser.error("Choose a single folder name under data/processed")
    expected = json.loads((root / "docs/ivydb-manifest.json").read_text(encoding="utf-8"))
    if args.verify:
        manifest = verify(raw, dataset, expected)
    else:
        if dataset.exists():
            parser.error("Dataset exists. Use --verify or choose a fresh folder with --name")
        manifest = build(raw, dataset, expected=expected)
    options = manifest["options"]
    print(f"{dataset}: {options['rows']:,} options, {options['dates']:,} sessions, "
          f"{options['usable_quotes']:,} standard two-sided quotes")


if __name__ == "__main__":
    main()
