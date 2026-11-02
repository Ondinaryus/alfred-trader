"""The spot path/JSON dependency is independent of authorization/execution."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from alfred_trader.spot.validation import check_path, strict_json


@pytest.mark.parametrize("text", [
    '{"x":1,"x":2}', '{"child":{"x":1,"x":2}}',
    '{"x":NaN}', '{"x":Infinity}', '{"x":-Infinity}', '[]', 'null', '1',
])
def test_strict_object_rejects_ambiguous_or_non_object_input(text):
    with pytest.raises(ValueError):
        strict_json(text)


def test_strict_object_preserves_valid_json_values():
    assert strict_json('{"a":[1,null,true],"b":{"c":"text"}}') == {
        "a": [1, None, True], "b": {"c": "text"}}


def test_absolute_external_path_can_be_checked_without_creating_it(tmp_path):
    path = tmp_path / "not-created.sqlite3"
    check_path(path)
    assert not path.exists()


@pytest.mark.parametrize("path", [Path("relative.sqlite3"), Path("relative/../db.sqlite3")])
def test_path_rejects_relative_or_traversing_names(path):
    with pytest.raises(ValueError, match="Absolute non-traversing"):
        check_path(path)


def test_absolute_parent_traversal_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="Absolute non-traversing"):
        check_path(tmp_path / ".." / "db.sqlite3")


def test_symlink_ancestor_is_rejected_without_following_it(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == tmp_path)
    with pytest.raises(ValueError, match="Symlink/reparse"):
        check_path(tmp_path / "db.sqlite3")


def test_reparse_ancestor_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "is_symlink", lambda self: False)
    monkeypatch.setattr(Path, "exists", lambda self: self == tmp_path)
    monkeypatch.setattr(Path, "lstat", lambda self: SimpleNamespace(st_file_attributes=1024))
    with pytest.raises(ValueError, match="Symlink/reparse"):
        check_path(tmp_path / "db.sqlite3")
