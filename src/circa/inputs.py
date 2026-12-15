"""Reading local CI artifacts safely: size limits, binary detection, and tolerant decoding."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

# Logs larger than this are analyzed from their end, where CI failures are reported.
MAX_LOG_BYTES = 50 * 1024 * 1024
# A share of NUL bytes this high in the first block means the file is not a text log.
_BINARY_SAMPLE_BYTES = 8192
_BINARY_NUL_SHARE = 0.01


class InputError(ValueError):
    """A local input file that cannot be read as a CI artifact."""


@dataclass(frozen=True)
class TextInput:
    """Decoded text of a local file plus notes on anything CIRCA had to change."""

    text: str
    notes: list[str] = field(default_factory=list)


def _looks_binary(sample: bytes) -> bool:
    return bool(sample) and sample.count(0) / len(sample) > _BINARY_NUL_SHARE


def read_log(path: Path, *, max_bytes: int = MAX_LOG_BYTES) -> TextInput:
    """Read a CI log as text.

    A missing file, a directory, or binary content raises ``InputError``. A log larger than
    ``max_bytes`` keeps only its last ``max_bytes`` (from the next line start), and bytes
    that are not UTF-8 are replaced; both are reported in ``notes``.
    """

    if not path.exists():
        raise InputError(f"file not found: {path}")
    if not path.is_file():
        raise InputError(f"not a regular file: {path}")
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > max_bytes:
                handle.seek(size - max_bytes)
            data = handle.read(max_bytes)
    except OSError as error:
        raise InputError(f"could not read {path}: {error.strerror or error}") from error
    if _looks_binary(data[:_BINARY_SAMPLE_BYTES]):
        raise InputError(f"{path} looks like a binary file, not a text CI log")
    notes: list[str] = []
    if size > max_bytes:
        newline = data.find(b"\n")
        data = data[newline + 1 :] if newline >= 0 else data
        notes.append(
            f"{path.name} is {size / 1024 / 1024:.1f} MiB; analyzed only its last {max_bytes // 1024 // 1024} MiB."
        )
    text = data.decode("utf-8", errors="replace")
    if "�" in text and b"\xef\xbf\xbd" not in data:
        notes.append(f"{path.name} is not valid UTF-8; undecodable bytes were replaced.")
    return TextInput(text, notes)


def read_bounded_bytes(path: Path, max_bytes: int, kind: str) -> bytes:
    """Read a whole structured file (such as XML) that must not be truncated."""

    if not path.exists():
        raise InputError(f"file not found: {path}")
    if not path.is_file():
        raise InputError(f"not a regular file: {path}")
    try:
        size = path.stat().st_size
        if size > max_bytes:
            raise InputError(f"{path} is {size} bytes; {kind} files over {max_bytes} bytes are not read")
        return path.read_bytes()
    except OSError as error:
        raise InputError(f"could not read {path}: {error.strerror or error}") from error
