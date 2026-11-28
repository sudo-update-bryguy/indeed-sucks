"""Command-line entry point for `indeed-sucks`."""

import argparse

from indeed_sucks import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="indeed-sucks",
        description=(
            "Find job listings, filter out the ones that don't fit, and rank the rest. "
            "It never logs in, applies, or submits anything."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.parse_args(argv)
    print("indeed-sucks is set up. Nothing to run yet.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
