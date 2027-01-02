


from collections.abc import Callable, Hashable, Iterable
import os
import string
import sys
from types import TracebackType
from typing import Any


def remap(x: float, in_min: float, in_max: float, out_min: float, out_max: float) -> float:
    """
    Scale x from range [in_min, in_max] to [out_min, out_max]
    Based on this StackOverflow answer: https://stackoverflow.com/a/43567380/2260
    """
    return (x - in_min) * (out_max - out_min) / (in_max - in_min) + out_min


def identifier(s: str, sep: str = "-") -> str:
    """
    First, all characters are lowercased, then, any character that is not in ascii_lowercase is replaced with ``sep``.

    :param str s: the string to create an identifier of
    :param str use_underscores: if set to true, underscores ("_") will be used instead of dashes ("-")
    :rtype: str
    """
    return "".join(c if c in string.ascii_lowercase else sep for c in s.lower())


def simple_memoize(obj: Callable[..., Any]) -> Callable[..., Any]:
    import functools

    cache = obj.cache = {}

    @functools.wraps(obj)
    def memoized_func(*args, **kwargs):
        key = str(args) + str(kwargs)
        if key not in cache:
            cache[key] = obj(*args, **kwargs)
        return cache[key]
    return memoized_func


class pushd(object):
    """
    Manage an os.chdir so that at the end of a with block, the path is set back to what it was
    """
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.old_path = os.getcwd()
        self.new_path = path

    def __enter__(self) -> None:
        os.chdir(self.new_path)

    def __exit__(self, exc_type: type[BaseException] | None, exc_val: BaseException | None, exc_tb: TracebackType | None) -> None:
        os.chdir(self.old_path)


class devnull(object):
    """
    Suppress sys.stdout so that it goes to devnull for duration of the with block
    """
    def __init__(self) -> None:
        self.stdout = sys.stdout

    def __enter__(self) -> None:
        sys.stdout = self

    def __exit__(self, exc_type: type[BaseException] | None, exc_val: BaseException | None, exc_tb: TracebackType | None) -> None:
        sys.stdout = self.stdout

    def write(self, _: Any) -> None:
        pass


def unique[T: Hashable](sequence: Iterable[T]) -> list[T]:
    """
    Return only the unique elements in sequence, preserving order.

    :param Sequence[T] sequence: the sequence to unique-ify
    :rtype: List[T]
    """
    seen = set()
    result = []
    for item in sequence:
        if item not in seen:
            result.append(item)
            seen.add(item)
    return result


def validate_path_within_root(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> str:
    """
    Raise ValueError if ``path`` is not within ``root`` (path traversal guard).

    Both paths are resolved to their canonical absolute forms before comparison,
    so symlinks, ``..`` components, and case differences on case-insensitive
    filesystems are all handled correctly.

    Parameters
    ----------
    path : str or os.PathLike
        The path to validate.
    root : str or os.PathLike
        The directory that ``path`` must reside within (or equal).

    Returns
    -------
    str
        The resolved canonical absolute path (result of ``os.path.realpath(path)``).

    Raises
    ------
    ValueError
        If the resolved ``path`` is outside the resolved ``root``.
    """
    real_root = os.path.normcase(os.path.realpath(root))
    real_path = os.path.realpath(path)

    try:
        # Check if different drives on Windows
        real_path_nc = os.path.normcase(real_path)
        prefix = os.path.commonpath((real_root, real_path_nc))
    except ValueError as e:
        raise ValueError(f"Path traversal detected: '{path}' escapes root '{root}'") from e

    if real_root != prefix:
        raise ValueError(f"Path traversal detected: '{path}' escapes root '{root}'")

    return real_path


def parse_string_to_list(line: str | None) -> list[str]:
    """Parse a line in the csv format into a list of strings"""
    if line is None:
        return []
    line = line.replace('\n', ' ')
    line = line.replace('\r', ' ')
    return [str(field.strip()) for field in line.split(',') if field.strip()]
