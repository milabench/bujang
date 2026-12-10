# Configuration file for the Sphinx documentation builder.
#
# https://www.sphinx-doc.org/en/master/usage/configuration.html

import os
import sys

# -- Path setup --------------------------------------------------------------

# autodoc imports bujang from the source tree, without installing it (installing
# builds the UI with npm). The modules documented in the API section only need
# the standard library; the server dependencies are mocked.
sys.path.insert(0, os.path.abspath(".."))


# -- Project information -----------------------------------------------------

project = "bujang"
copyright = "2026, Mila IDT"
author = "Mila IDT"


# -- General configuration ---------------------------------------------------

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.napoleon",
    "sphinx_design",
    "myst_parser",
    "sphinxcontrib.mermaid",
]

autodoc_mock_imports = [
    "argklass",
    "croniter",
    "fastapi",
    "filelock",
    "flask",
    "mcp",
    "requests",
    "sqlalchemy",
    "torch",
    "uvicorn",
    "voir",
    "yaml",
]

templates_path = ["_templates"]

exclude_patterns = [
    "_build",
    "Thumbs.db",
    ".DS_Store",
    "presentation",
    "*.md",
    "requirements.txt",
]


# -- Options for HTML output -------------------------------------------------

html_theme = "sphinx_book_theme"

html_theme_options = {
    "repository_url": "https://github.com/milabench/bujang",
    "path_to_docs": "docs",
    "use_repository_button": True,
    "use_edit_page_button": True,
}

html_static_path = ["_static"]

source_suffix = {
    ".rst": "restructuredtext",
    ".md": "markdown",
}
