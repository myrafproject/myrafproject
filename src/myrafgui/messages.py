"""What the window says about an error: the library's own messages name the arguments of its methods."""

from __future__ import annotations

from myraflib.utils import Fixer

WORDS = {  # what the library tells a script to do, and what to do in the window instead
    "; pass overwrite=True to replace it": "",  # a tool asks before it replaces a file
    "pass force=True": "tick “Correct again”",
    "match_iraf=True": "tick “As IRAF (exact pixels, slower)”",
    " (save_to=...)": "",
    " with save_to": "",
}


def error_text(exc: BaseException) -> str:
    """Return what ``exc`` says, in the words of the window."""
    text = Fixer.error_text(exc)
    for argument, words in WORDS.items():
        text = text.replace(argument, words)
    return text
