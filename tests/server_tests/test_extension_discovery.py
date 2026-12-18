import pathlib
import sys

import pytest

from consortium.server.services.extensions.extension_discovery import (
    MANIFEST_FILE_NAME,
    find_extension_manifests,
    find_hidden_extension_manifests,
)


def _extension(directory: pathlib.Path) -> pathlib.Path:
    directory.mkdir(parents=True, exist_ok=True)
    manifest = directory / MANIFEST_FILE_NAME
    manifest.write_text(
        '{"entry_point": "plugin:Plugin", "enabled": true, "type": "plugin"}',
        encoding="utf-8",
    )
    return manifest


def test_extensions_are_found_under_grouping_directories_in_sorted_order(tmp_path):
    nested = _extension(tmp_path / "vendor" / "suite" / "a_plugin")
    top_level = _extension(tmp_path / "b_plugin")
    middle = _extension(tmp_path / "c_plugin")

    assert find_extension_manifests(directory=tmp_path) == [top_level, middle, nested]


def test_nothing_below_a_extension_root_is_another_extension(tmp_path):
    outer = _extension(tmp_path / "plugin")
    _extension(tmp_path / "plugin" / "tests" / "fixtures" / "fake_plugin")
    _extension(tmp_path / "plugin" / "payloads" / "browser_extension")

    assert find_extension_manifests(directory=tmp_path) == [outer]


def test_a_extension_root_itself_can_be_searched(tmp_path):
    manifest = _extension(tmp_path)
    _extension(tmp_path / "nested")

    assert find_extension_manifests(directory=tmp_path) == [manifest]


@pytest.mark.parametrize("skipped", [".git", ".venv", "__pycache__"])
def test_hidden_and_cache_directories_are_skipped(tmp_path, skipped):
    _extension(tmp_path / skipped / "plugin")

    assert find_extension_manifests(directory=tmp_path) == []


def test_a_file_that_only_resembles_the_manifest_is_not_one(tmp_path):
    (tmp_path / "plugin").mkdir()
    (tmp_path / "plugin" / f"{MANIFEST_FILE_NAME}.bak").write_text("{}")

    assert find_extension_manifests(directory=tmp_path) == []


def test_symlinked_directories_are_not_followed(tmp_path):
    _extension(tmp_path / "outside" / "plugin")
    (tmp_path / "extensions").mkdir()
    try:
        (tmp_path / "extensions" / "linked").symlink_to(
            tmp_path / "outside", target_is_directory=True
        )
    except OSError:
        pytest.skip("Creating symlinks needs extra privileges on this platform.")

    assert find_extension_manifests(directory=tmp_path / "extensions") == []


def test_a_missing_directory_has_no_extensions(tmp_path):
    assert find_extension_manifests(directory=tmp_path / "missing") == []


def test_extensions_hidden_inside_a_extension_are_found_for_a_warning(tmp_path):
    _extension(tmp_path)
    first = _extension(tmp_path / "tests" / "fixtures" / "fake_plugin")
    second = _extension(tmp_path / "tests" / "fixtures" / "fake_plugin" / "deeper")

    assert find_hidden_extension_manifests(extension_directory=tmp_path) == sorted(
        [first, second]
    )


@pytest.mark.parametrize(
    "content",
    [
        '{"manifest_version": 3, "name": "Browser extension payload"}',
        "not json",
        '{"entry_point": "plugin:Plugin"}',
    ],
)
def test_files_that_are_not_extension_manifests_are_not_hidden_extensions(
    tmp_path, content
):
    _extension(tmp_path)
    (tmp_path / "payloads").mkdir()
    (tmp_path / "payloads" / MANIFEST_FILE_NAME).write_text(content, encoding="utf-8")

    assert find_hidden_extension_manifests(extension_directory=tmp_path) == []


def test_hidden_and_cache_directories_are_not_searched_for_hidden_extensions(
    tmp_path,
):
    _extension(tmp_path)
    _extension(tmp_path / ".venv" / "plugin")
    _extension(tmp_path / "__pycache__" / "plugin")

    assert find_hidden_extension_manifests(extension_directory=tmp_path) == []


def test_a_directory_named_like_the_manifest_is_not_one(tmp_path):
    (tmp_path / "plugin" / MANIFEST_FILE_NAME).mkdir(parents=True)

    assert find_extension_manifests(directory=tmp_path) == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junctions")
def test_junctions_are_not_followed(tmp_path):
    import _winapi

    _extension(tmp_path / "outside" / "plugin")
    (tmp_path / "extensions").mkdir()
    _winapi.CreateJunction(
        str(tmp_path / "outside"), str(tmp_path / "extensions" / "linked")
    )

    assert find_extension_manifests(directory=tmp_path / "extensions") == []
    root = _extension(tmp_path / "root")
    _winapi.CreateJunction(str(tmp_path / "outside"), str(tmp_path / "root" / "linked"))
    assert find_hidden_extension_manifests(extension_directory=root.parent) == []
