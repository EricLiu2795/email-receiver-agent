"""Validate local H4 Action dogfood JSON without model/provider execution."""

import argparse

from evaluation.action_dogfood.loader import load_dataset


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Validate H4 Action dogfood cases.")
    parser.add_argument("--path", required=True, help="A JSON case or directory of JSON cases.")
    arguments = parser.parse_args(argv)
    cases = load_dataset(arguments.path)
    print(f"Validated {len(cases)} dogfood case(s) from {arguments.path}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
