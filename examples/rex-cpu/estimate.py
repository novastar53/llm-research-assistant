"""Small deterministic CPU workload for the Scientist/rex walkthrough."""

import argparse
import json
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("terms", type=int)
    args = parser.parse_args()
    if args.terms < 1:
        parser.error("terms must be positive")
    result = {"terms": args.terms, "sum_of_squares": sum(i * i for i in range(1, args.terms + 1))}
    out = Path(os.environ["REX_ARTIFACTS"])
    (out / "result.json").write_text(json.dumps(result) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
