class NothingToDo(Exception):
    """Raised when there's nothing to do"""


class AlignError(Exception):
    """Raised when cannot align"""


class NumberOfElementError(Exception):
    """Raised when number of elements never met"""


class OverCorrection(Exception):
    """Raised when trying to correct a file multiple times"""


class CardNotFound(Exception):
    """Raised when the key not found in the header"""


class Unsolvable(Exception):
    """Raised when the data is not plate solvable"""


class ImageError(NumberOfElementError):
    """
    Raised when an operation on many images fails for one of them.

    `file` is the path of the image and `error` is what went wrong. It is also a
    NumberOfElementError, the only error there was before, when no image was left.
    """

    def __init__(self, file: str, error: Exception) -> None:
        super().__init__(file, error)
        self.file = file
        self.error = error

    def __str__(self) -> str:
        return f"{self.file}: {type(self.error).__name__}: {self.error}"
