"""How Sphinx builds MYRaf's documentation: ``tox -e docs`` writes it to ``docs/_build/html``."""

import logging
import sys
from pathlib import Path

from myraflib import __version__

sys.path.insert(0, str(Path(__file__).parent))  # for commands.py

project = "MYRaf"
author = "Mohammad S.Niaei and Yücel KILIÇ"
project_copyright = f"%Y, {author}"
version = release = __version__

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.autosummary",  # a page for each method, made from its docstring
    "sphinx.ext.intersphinx",  # links to the projects below
    "sphinx.ext.viewcode",
    "sphinx_copybutton",
    "commands",  # the pages of the myraf commands, made from their parser
    "myst_nb",  # the example notebooks
]
templates_path = ["_templates"]
exclude_patterns = ["_build"]

# ----- the API pages ----------------------------------------------------------

autodoc_member_order = "bysource"
python_maximum_signature_line_length = 90  # a longer one has a line for each parameter
toc_object_entries = False

intersphinx_mapping = {
    "python": ("https://docs.python.org/3", None),
    "numpy": ("https://numpy.org/doc/stable", None),
    "astropy": ("https://docs.astropy.org/en/stable", None),
    "photutils": ("https://docs.astropy.org/projects/photutils/en/stable", None),
    "ccdproc": ("https://docs.astropy.org/projects/ccdproc/en/stable", None),
}
intersphinx_timeout = 20

nitpicky = True  # a name in the docs that leads nowhere is a fault, except
nitpick_ignore_regex = [
    # names of other projects, which have no page there, or cannot be found while the site does not answer
    ("py:.*", r"(astropy|ccdproc|collections|logging|numpy|pathlib|photutils|threading)(\..*)?"),
    # what ``Fits.timing`` returns: its docstring tells what is in it
    ("py:class", r"myraflib\._timing\.Timing"),
    # the ways to give a position, which the docstring of ``parse_coords`` tells
    ("py:class", r"myraflib\._astrometry\.CoordInput"),
    # in ``tables``, which imports them for type checkers only
    ("py:class", r"Path|QTable|Timing"),
]


class _Unreachable(logging.Filter):
    """Build without the links to a project whose site does not answer, instead of failing."""

    def filter(self, record: logging.LogRecord) -> bool:
        if "failed to reach any of the inventories" in str(record.msg):
            record.levelno, record.levelname = logging.INFO, "INFO"
        return True


logging.getLogger("sphinx.sphinx.ext.intersphinx").addFilter(_Unreachable())

# ----- the example notebooks --------------------------------------------------

nb_execution_mode = "force"  # they are stored without results, and run here
nb_execution_in_temp = True
nb_execution_timeout = 180  # seconds for one cell
nb_execution_raise_on_error = True
nb_output_stderr = "warn"  # a message from a cell is a fault

# ----- the pages --------------------------------------------------------------

html_theme = "furo"
html_title = f"MYRaf {release}"
html_logo = html_favicon = "../src/myrafgui/assets/myraf.png"

copybutton_prompt_text = r">>> |\.\.\. |\$ "  # the copy button leaves the prompts and the output out
copybutton_prompt_is_regexp = True
copybutton_selector = ":not(.output) > div.highlight pre"  # not on what a notebook's cell prints
