"""Sphinx configuration. ``scripts/check`` and Read the Docs both fail on any warning."""

from pathlib import Path
import runpy

project = "kepos"
author = "kepos contributors"
copyright = author
# The version under documentation is read from the source tree, not from an installed copy.
release = runpy.run_path(str(Path(__file__).resolve().parents[1] / "src" / "kepos" / "__init__.py"))["__version__"]
version = release

extensions = ["myst_parser"]
source_suffix = {".md": "markdown"}
root_doc = "index"
exclude_patterns = ["_build"]
myst_heading_anchors = 3

html_theme = "furo"
html_title = f"kepos {release}"
