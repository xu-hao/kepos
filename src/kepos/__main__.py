"""Module entry point for ``python -m kepos``."""

from __future__ import annotations

import sys

from kepos.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
