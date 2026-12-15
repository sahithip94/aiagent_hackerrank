"""Tests for the media path gate.

Every rejection case here is a way a stored string could try to read a file
outside the dataset's media directory.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from orchestrate.data.errors import RecordNotFoundError, UnsafeMediaPathError
from orchestrate.data.media import MediaResolver, split_media_paths


@pytest.fixture()
def dataset(tmp_path: Path) -> Path:
    root = tmp_path / "dataset"
    (root / "media" / "acme" / "videos").mkdir(parents=True)
    (root / "media" / "acme" / "one.jpg").write_bytes(b"jpg")
    (root / "media" / "acme" / "videos" / "two.mp4").write_bytes(b"mp4")
    (root / "campaign_briefs").mkdir()
    (root / "campaign_briefs" / "acme.md").write_text("# Acme", encoding="utf-8")
    return root


# --------------------------------------------------------------------------
# splitting
# --------------------------------------------------------------------------


def test_split_media_paths_handles_newlines_and_blanks() -> None:
    assert split_media_paths(None) == ()
    assert split_media_paths("") == ()
    assert split_media_paths("media/a.jpg\n\nmedia/b.mp4\n") == (
        "media/a.jpg",
        "media/b.mp4",
    )
    assert split_media_paths("media/a.jpg\r\nmedia/b.mp4") == (
        "media/a.jpg",
        "media/b.mp4",
    )


# --------------------------------------------------------------------------
# accepted paths
# --------------------------------------------------------------------------


def test_resolves_valid_path_inside_media(dataset: Path) -> None:
    resolver = MediaResolver(dataset)
    resolved = resolver.resolve("media/acme/one.jpg")
    assert resolved == (dataset / "media" / "acme" / "one.jpg").resolve()


def test_resolves_with_surrounding_whitespace(dataset: Path) -> None:
    resolver = MediaResolver(dataset)
    assert resolver.resolve("  media/acme/one.jpg  ").is_file()


def test_resolve_cell_resolves_every_entry(dataset: Path) -> None:
    resolver = MediaResolver(dataset)
    paths = resolver.resolve_cell("media/acme/one.jpg\nmedia/acme/videos/two.mp4")
    assert len(paths) == 2
    assert all(path.is_file() for path in paths)


def test_missing_file_is_separate_from_safety(dataset: Path) -> None:
    resolver = MediaResolver(dataset)
    with pytest.raises(RecordNotFoundError):
        resolver.resolve("media/acme/missing.jpg", must_exist=True)
    # Unsafe paths never fall through to the existence check.
    with pytest.raises(UnsafeMediaPathError):
        resolver.resolve("../outside.jpg", must_exist=True)


# --------------------------------------------------------------------------
# rejected paths
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
        "media\\acme\\one.jpg",
        "../outside.jpg",
        "media/../../outside.jpg",
        "media/./../outside.jpg",
        "campaign_briefs/acme.md",
        "media/acme",
        "media/acme/\x00one.jpg",
    ],
)
def test_unsafe_paths_are_rejected(dataset: Path, raw: str) -> None:
    resolver = MediaResolver(dataset)
    with pytest.raises(UnsafeMediaPathError):
        resolver.resolve(raw)


def test_symlink_escape_is_rejected(dataset: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    link = dataset / "media" / "escape"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available in this environment")

    resolver = MediaResolver(dataset)
    with pytest.raises(UnsafeMediaPathError):
        resolver.resolve("media/escape/secret.txt")


def test_media_root_is_the_dataset_media_directory(dataset: Path) -> None:
    resolver = MediaResolver(dataset)
    assert resolver.media_root == (dataset / "media").resolve()
    assert resolver.exists()
