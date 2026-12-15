"""Safe resolution of ``ads.media_path`` values to files on disk.

Why this module exists
----------------------
``media_path`` is free text inside a database row. Treating it as a filesystem
path without checks would let a bad row read ``../../secrets.txt`` or
``C:\\Windows\\win.ini``. This module is the single gate between a stored
string and a real file.

Rules
-----
* The stored value is always dataset-relative and uses ``/`` separators.
* It must resolve to a path **inside** ``<dataset>/media`` after symlinks are
  followed. Absolute paths, drive letters, backslashes, ``..`` parts, and
  symlinks that point outside are rejected, never rewritten.
* A missing file is a separate condition (``must_exist=True`` raises
  :class:`RecordNotFoundError`); the resolver does not decide whether a gap is
  fatal.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

from orchestrate.data.errors import RecordNotFoundError, UnsafeMediaPathError

_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")


def split_media_paths(cell: str | None) -> tuple[str, ...]:
    """Split a newline-separated ``media_path`` cell into individual paths.

    Empty lines and surrounding whitespace are ignored. No other rewriting
    happens here; each returned entry is still checked by the resolver.
    """
    if cell is None:
        return ()
    normalised = cell.replace("\r\n", "\n").replace("\r", "\n")
    parts = []
    for line in normalised.split("\n"):
        text = line.strip()
        if text:
            parts.append(text)
    return tuple(parts)


class MediaResolver:
    """Resolve stored media paths to files under ``<dataset>/media``.

    One resolver is created per dataset and reused, because it only reads two
    configuration values.
    """

    def __init__(self, dataset_root: str | Path) -> None:
        self._dataset_root = Path(dataset_root).resolve()
        self._media_root = (self._dataset_root / "media").resolve()

    @property
    def dataset_root(self) -> Path:
        return self._dataset_root

    @property
    def media_root(self) -> Path:
        return self._media_root

    def exists(self) -> bool:
        """Return whether the media directory itself is present."""
        return self._media_root.is_dir()

    def resolve(self, raw_path: str, *, must_exist: bool = False) -> Path:
        """Return the absolute path for one stored entry.

        Raises
        ------
        UnsafeMediaPathError
            If the entry is empty, absolute, uses backslashes, contains ``..``,
            or resolves outside the media directory.
        RecordNotFoundError
            If ``must_exist`` is true and the resolved file is absent.
        """
        text = raw_path.strip()
        if not text:
            raise UnsafeMediaPathError(raw_path=raw_path, reason="path is empty")
        if "\x00" in text:
            raise UnsafeMediaPathError(
                raw_path=raw_path, reason="path contains a NUL character"
            )
        if "\\" in text:
            raise UnsafeMediaPathError(
                raw_path=raw_path,
                reason="backslash separators are not part of the media path format",
            )
        if _DRIVE_PREFIX.match(text):
            raise UnsafeMediaPathError(
                raw_path=raw_path, reason="drive-letter paths are not allowed"
            )

        pure = PurePosixPath(text)
        if pure.is_absolute():
            raise UnsafeMediaPathError(
                raw_path=raw_path, reason="absolute paths are not allowed"
            )
        if any(part == ".." for part in pure.parts):
            raise UnsafeMediaPathError(
                raw_path=raw_path, reason="'..' path segments are not allowed"
            )

        candidate = self._dataset_root.joinpath(*pure.parts)
        resolved = candidate.resolve()
        if resolved == self._media_root:
            raise UnsafeMediaPathError(
                raw_path=raw_path, reason="path resolves to the media directory itself"
            )
        if not resolved.is_relative_to(self._media_root):
            raise UnsafeMediaPathError(
                raw_path=raw_path,
                reason=f"path resolves outside {self._media_root}",
            )
        if resolved.is_dir():
            raise UnsafeMediaPathError(
                raw_path=raw_path, reason="path resolves to a directory, not a file"
            )
        if must_exist and not resolved.is_file():
            raise RecordNotFoundError(kind="media file", record_id=str(resolved))
        return resolved

    def resolve_cell(
        self, cell: str | None, *, must_exist: bool = False
    ) -> tuple[Path, ...]:
        """Resolve every entry in a multi-path ``media_path`` cell."""
        return tuple(
            self.resolve(path, must_exist=must_exist)
            for path in split_media_paths(cell)
        )
