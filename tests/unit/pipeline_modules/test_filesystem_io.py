import builtins
import json
from pathlib import Path

import pytest

from spec2code.pipeline_modules import filesystem_io as fs


def test_text_and_json_roundtrip_create_parents_and_append(tmp_path):
    path = tmp_path / "nested" / "source.c"
    assert not fs.file_exists(str(path))
    assert fs.read_file(str(path)) is None
    assert fs.write_file(str(path), "/* ü */\n")
    assert fs.write_file(str(path), "int x;\n", mode="a")
    assert fs.file_exists(str(path))
    assert fs.read_file(str(path)) == "/* ü */\nint x;\n"
    output = tmp_path / "other" / "result.json"
    assert fs.export_json(str(output), {"passed": True, "findings": []})
    assert json.loads(output.read_text()) == {"passed": True, "findings": []}


def test_directory_listing_and_nonrecursive_deletion(tmp_path):
    folder = tmp_path / "empty"
    assert not fs.directory_exists(str(folder))
    assert fs.list_files(str(folder)) == []
    assert fs.list_directories(str(folder)) == []
    assert not fs.delete_directory(str(folder))
    assert fs.create_directory(str(folder))
    assert fs.create_directory(str(folder))
    source = folder / "x.c"
    source.write_text("int x;")
    assert fs.list_files(str(folder)) == ["x.c"]
    assert fs.list_directories(str(tmp_path)) == ["empty"]
    assert not fs.delete_directory(str(folder))  # Never recursively discard files.
    assert fs.delete_file(str(source))
    assert not fs.delete_file(str(source))
    assert fs.delete_directory(str(folder))


@pytest.mark.parametrize("operation", ["read", "write", "json"])
def test_io_errors_are_reported_without_claiming_success(tmp_path, monkeypatch, capsys, operation):
    path = tmp_path / "file"
    path.write_text("original")

    def denied(*args, **kwargs):
        raise PermissionError("fixture permission denied")

    monkeypatch.setattr(builtins, "open", denied)
    result = {
        "read": lambda: fs.read_file(str(path)),
        "write": lambda: fs.write_file(str(path), "replacement"),
        "json": lambda: fs.export_json(str(path), {}),
    }[operation]()
    assert result is (None if operation == "read" else False)
    assert "fixture permission denied" in capsys.readouterr().out


@pytest.mark.parametrize("function,os_operation", [
    ("create_directory", "makedirs"), ("delete_file", "remove"),
    ("delete_directory", "rmdir"), ("list_files", "listdir"), ("list_directories", "listdir"),
])
def test_directory_and_removal_errors(tmp_path, monkeypatch, capsys, function, os_operation):
    path = tmp_path / "target"
    if function == "delete_file":
        path.write_text("original")
    else:
        path.mkdir()

    def denied(*args, **kwargs):
        raise PermissionError("fixture permission denied")

    monkeypatch.setattr(fs.os, os_operation, denied)
    result = getattr(fs, function)(str(path))
    assert result == ([] if function.startswith("list_") else False)
    assert "fixture permission denied" in capsys.readouterr().out


@pytest.mark.parametrize("recursive,keep_tree", [(True, True), (True, False), (False, False)])
def test_copy_filters_headers_and_preserves_or_flattens_tree(tmp_path, recursive, keep_tree):
    source, destination = tmp_path / "input", tmp_path / "output"
    (source / "nested").mkdir(parents=True)
    (source / "types.h").write_text("typedef int T;")
    (source / "ignore.c").write_text("int ignored;")
    (source / "nested" / "limits.h").write_text("#define LIMIT 10")
    result = fs.copy_files(str(source), str(destination), extensions=[".h"], recursive=recursive, keep_tree=keep_tree)
    expected = {destination / "types.h"}
    if recursive:
        expected.add(destination / "nested" / "limits.h" if keep_tree else destination / "limits.h")
    assert result["success"] is True
    assert result["error"] is None
    assert {Path(path) for path in result["copied"]} == expected
    assert {path for path in destination.rglob("*") if path.is_file()} == expected
    assert (destination / "types.h").read_text() == "typedef int T;"


@pytest.mark.parametrize("recursive", [False, True])
def test_copy_without_overwrite_reports_skips_then_can_replace(tmp_path, recursive):
    source, destination = tmp_path / "input", tmp_path / "output"
    source.mkdir()
    destination.mkdir()
    (source / "types.h").write_text("new")
    (destination / "types.h").write_text("old")
    result = fs.copy_files(str(source), str(destination), recursive=recursive, overwrite=False)
    assert result == {"success": True, "copied": [], "skipped": [str(source / "types.h")], "error": None}
    assert (destination / "types.h").read_text() == "old"
    assert fs.copy_files(str(source), str(destination), recursive=recursive)["success"]
    assert (destination / "types.h").read_text() == "new"


def test_copy_missing_source_and_copy_failure(tmp_path, monkeypatch):
    source, destination = tmp_path / "input", tmp_path / "output"
    result = fs.copy_files(str(source), str(destination))
    assert not result["success"]
    assert "Source directory does not exist" in result["error"]
    assert not destination.exists()
    source.mkdir()
    (source / "types.h").write_text("header")

    def denied(*args, **kwargs):
        raise PermissionError("copy denied")

    monkeypatch.setattr(fs.shutil, "copy2", denied)
    result = fs.copy_files(str(source), str(destination))
    assert not result["success"]
    assert result["copied"] == []
    assert "copy denied" in result["error"]
