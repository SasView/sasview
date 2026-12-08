"""Unit tests for the Qt-free parts of background data loading: path discovery, outcome rules and status wording."""

import errno
import os
import threading
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from sas.data_load_discovery import (
    LoadDiagnostic,
    LoadOutcome,
    LoadResult,
    classify_outcome,
    expand_paths,
)


def touch(path: Path) -> str:
    path.write_text("1 2 3\n")
    return str(path)


def expand(paths, cancel=None):
    return expand_paths([str(p) for p in paths], cancel or threading.Event())


class FakeEntry:
    def __init__(self, folder, name, is_file=True):
        self.name = name
        self.path = os.path.join(folder, name)
        self._is_file = is_file

    def is_file(self):
        if isinstance(self._is_file, Exception):
            raise self._is_file
        return self._is_file


class FakeScandir:
    """Stands in for os.scandir(folder): yields the entries, then raises ``error`` if one is given."""

    def __init__(self, entries, error=None):
        self._entries = entries
        self._error = error

    def __enter__(self):
        return self._iterate()

    def __exit__(self, *exc):
        return False

    def _iterate(self):
        yield from self._entries
        if self._error:
            raise self._error


def fake_scandir(monkeypatch, folder, make):
    real = os.scandir
    monkeypatch.setattr(os, "scandir", lambda path: make() if path == str(folder) else real(path))


class TestExpandPaths:
    def test_order_folders_and_dotfiles(self, tmp_path):
        folder = tmp_path / "folder"
        (folder / "sub").mkdir(parents=True)
        c, b = touch(folder / "c.txt"), touch(folder / "b.txt")
        touch(folder / ".hidden")
        first, dotfile = touch(tmp_path / "z.txt"), touch(tmp_path / ".explicit")

        files, diagnostics, complete = expand([first, folder, dotfile])

        # Folder contents are sorted and inserted at the folder's position; subfolders and dotfiles
        # inside folders are skipped, an explicit dotfile is kept.
        assert files == [first, b, c, dotfile]
        assert diagnostics == [] and complete

    def test_duplicates_are_kept(self, tmp_path):
        folder = tmp_path / "folder"
        folder.mkdir()
        a = touch(folder / "a.txt")

        files, _, _ = expand([a, folder, a])

        assert files == [a, a, a]

    def test_missing_input_is_reported(self, tmp_path):
        good = touch(tmp_path / "good.txt")
        missing = str(tmp_path / "missing.txt")

        files, diagnostics, complete = expand([missing, good])

        assert files == [good]
        assert diagnostics == [LoadDiagnostic(missing, "Not found")]
        assert complete

    def test_permission_denied_is_not_reported_as_missing(self, tmp_path, monkeypatch):
        locked = str(tmp_path / "locked")
        real_stat = os.stat

        def stat(path, *args, **kwargs):
            if path == locked:
                raise PermissionError(errno.EACCES, "Permission denied", path)
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(os, "stat", stat)
        _, diagnostics, _ = expand([locked])

        assert len(diagnostics) == 1
        assert diagnostics[0].path == locked and "Permission denied" in diagnostics[0].message

    def test_unreadable_folder_is_reported_and_not_a_cancellation(self, tmp_path, monkeypatch):
        good, good2 = touch(tmp_path / "good.txt"), touch(tmp_path / "good2.txt")
        unreadable = tmp_path / "unreadable"
        unreadable.mkdir()

        def refuse():
            raise PermissionError(errno.EACCES, "Permission denied")

        fake_scandir(monkeypatch, unreadable, refuse)
        files, diagnostics, complete = expand([good, unreadable, good2])

        assert files == [good, good2]
        assert [d.path for d in diagnostics] == [str(unreadable)]
        assert complete

    def test_failing_entry_is_reported_and_others_kept(self, tmp_path, monkeypatch):
        folder = tmp_path / "folder"
        folder.mkdir()
        entries = [FakeEntry(folder, "b.txt"), FakeEntry(folder, "bad.txt", OSError("I/O error")),
                   FakeEntry(folder, "a.txt")]
        fake_scandir(monkeypatch, folder, lambda: FakeScandir(entries))

        files, diagnostics, complete = expand([folder])

        assert files == [os.path.join(folder, "a.txt"), os.path.join(folder, "b.txt")]
        assert diagnostics == [LoadDiagnostic(os.path.join(folder, "bad.txt"), "I/O error")]
        assert complete

    def test_listing_failing_partway_keeps_entries_found(self, tmp_path, monkeypatch):
        folder = tmp_path / "folder"
        folder.mkdir()
        entries = [FakeEntry(folder, "b.txt"), FakeEntry(folder, "a.txt")]
        fake_scandir(monkeypatch, folder, lambda: FakeScandir(entries, OSError("listing failed")))

        files, diagnostics, complete = expand([folder])

        assert files == [os.path.join(folder, "a.txt"), os.path.join(folder, "b.txt")]
        assert diagnostics == [LoadDiagnostic(str(folder), "listing failed")]
        assert complete

    def test_empty_folder(self, tmp_path):
        assert expand([tmp_path]) == ([], [], True)

    def test_cancel_before_start(self, tmp_path):
        cancel = threading.Event()
        cancel.set()

        assert expand([touch(tmp_path / "a.txt")], cancel) == ([], [], False)

    def test_cancel_between_folder_entries(self, tmp_path, monkeypatch):
        folder = tmp_path / "folder"
        folder.mkdir()
        cancel = threading.Event()

        class CancellingEntry(FakeEntry):
            def is_file(self):
                cancel.set()
                return True

        entries = [CancellingEntry(folder, "a.txt"), FakeEntry(folder, "b.txt")]
        fake_scandir(monkeypatch, folder, lambda: FakeScandir(entries))
        later = touch(tmp_path / "later.txt")

        files, _, complete = expand([folder, later], cancel)

        assert not complete
        assert later not in files


def result(outcome, total=3, loaded_files=2, added=4, diagnostics=1, paths=("a",)):
    return LoadResult(
        id=1, paths=paths, outcome=outcome, total=total, attempted=total or 0, loaded_files=loaded_files,
        added=added, diagnostics=tuple(LoadDiagnostic(f"p{i}", "bad") for i in range(diagnostics)),
    )


class TestOutcome:
    @pytest.mark.parametrize(
        "kwargs, expected",
        [
            (dict(shutting_down=True, skipped=True, total=None, added=0, has_diagnostics=True), LoadOutcome.SHUTDOWN),
            (dict(shutting_down=False, skipped=True, total=None, added=0, has_diagnostics=False),
             LoadOutcome.CANCELLED),
            (dict(shutting_down=False, skipped=True, total=5, added=2, has_diagnostics=True), LoadOutcome.CANCELLED),
            # The worker never reported discovery: never a success.
            (dict(shutting_down=False, skipped=False, total=None, added=0, has_diagnostics=False), LoadOutcome.FAILED),
            (dict(shutting_down=False, skipped=False, total=0, added=0, has_diagnostics=False),
             LoadOutcome.NOTHING_TO_LOAD),
            # Files that parsed cleanly but held no measurements
            (dict(shutting_down=False, skipped=False, total=3, added=0, has_diagnostics=False),
             LoadOutcome.NOTHING_TO_LOAD),
            (dict(shutting_down=False, skipped=False, total=3, added=3, has_diagnostics=False), LoadOutcome.SUCCESS),
            (dict(shutting_down=False, skipped=False, total=3, added=2, has_diagnostics=True), LoadOutcome.PARTIAL),
            (dict(shutting_down=False, skipped=False, total=3, added=0, has_diagnostics=True), LoadOutcome.FAILED),
            # Only invalid paths
            (dict(shutting_down=False, skipped=False, total=0, added=0, has_diagnostics=True), LoadOutcome.FAILED),
        ],
    )
    def test_rules(self, kwargs, expected):
        assert classify_outcome(**kwargs) is expected

    @pytest.mark.parametrize(
        "load_result, text",
        [
            (result(LoadOutcome.SUCCESS, total=12, loaded_files=12, added=12, diagnostics=0),
             "Loaded 12 measurement(s) from 12 file(s)"),
            (result(LoadOutcome.PARTIAL, total=15, loaded_files=12, diagnostics=3),
             "Loaded 12 of 15 file(s) – 3 problem(s)"),
            (result(LoadOutcome.FAILED, total=15, added=0), "None of the 15 file(s) could be loaded"),
            (result(LoadOutcome.FAILED, total=0, added=0), "1 path(s) could not be loaded"),
            (result(LoadOutcome.FAILED, total=None, added=0, diagnostics=2), "2 path(s) could not be loaded"),
            (result(LoadOutcome.NOTHING_TO_LOAD, total=0, added=0, diagnostics=0, paths=("folder",)),
             "No loadable files found in folder"),
            (result(LoadOutcome.NOTHING_TO_LOAD, total=0, added=0, diagnostics=0, paths=("a", "b")),
             "No loadable files found in 2 items"),
            (result(LoadOutcome.NOTHING_TO_LOAD, total=3, added=0, diagnostics=0), "No data found in 3 file(s)"),
            (result(LoadOutcome.CANCELLED, total=15, loaded_files=4), "Loading cancelled – loaded 4 of 15 file(s)"),
            (result(LoadOutcome.CANCELLED, total=None), "Loading cancelled"),
            (result(LoadOutcome.CANCELLED, total=0, loaded_files=0), "Loading cancelled"),
            (result(LoadOutcome.SHUTDOWN), ""),
        ],
    )
    def test_summary(self, load_result, text):
        assert load_result.summary() == text
        assert "0 of 0" not in load_result.summary()

    def test_needs_report(self):
        assert result(LoadOutcome.PARTIAL).needs_report
        assert result(LoadOutcome.CANCELLED).needs_report
        assert not result(LoadOutcome.CANCELLED, diagnostics=0).needs_report
        assert not result(LoadOutcome.NOTHING_TO_LOAD, diagnostics=0).needs_report
        assert not result(LoadOutcome.SHUTDOWN).needs_report

    def test_result_is_frozen(self):
        with pytest.raises(FrozenInstanceError):
            result(LoadOutcome.SUCCESS).added = 0
