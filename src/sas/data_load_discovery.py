"""
Qt-free parts of background data loading: the result types, the outcome rules and path discovery.

The GUI side lives in :mod:`sas.data_load_controller`. Everything here can be used and tested without Qt.
"""

import errno
import os
import stat
import threading
from dataclasses import dataclass
from enum import Enum, auto

# Diagnostic path for errors that can't be tied to a file.
LOADER_PATH = "<loader>"


@dataclass(frozen=True)
class LoadDiagnostic:
    """A problem with one input or file. ``path`` is never empty (``LOADER_PATH`` if no file applies)."""

    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


class LoadOutcome(Enum):
    SUCCESS = auto()  # at least one measurement added, no diagnostics
    PARTIAL = auto()  # some measurements added, some diagnostics
    FAILED = auto()  # nothing added, diagnostics present
    NOTHING_TO_LOAD = auto()  # no diagnostics and nothing added
    CANCELLED = auto()  # cancellation caused at least one entry or file to be skipped
    SHUTDOWN = auto()  # abandoned because the application is quitting; never shown to the user


def classify_outcome(
    *, shutting_down: bool, skipped: bool, total: int | None, added: int, has_diagnostics: bool
) -> LoadOutcome:
    """The outcome of a finished request. The rules are checked in order."""
    if shutting_down:
        return LoadOutcome.SHUTDOWN
    if skipped:
        return LoadOutcome.CANCELLED
    if total is None:
        # The worker stopped without reporting discovery; this can never be a success.
        return LoadOutcome.FAILED
    if not has_diagnostics:
        return LoadOutcome.SUCCESS if added else LoadOutcome.NOTHING_TO_LOAD
    return LoadOutcome.PARTIAL if added else LoadOutcome.FAILED


@dataclass(frozen=True)
class LoadResult:
    """An immutable snapshot of a finished load request."""

    id: int
    paths: tuple[str, ...]
    outcome: LoadOutcome
    total: int | None  # eligible files found by discovery; None if discovery never finished
    attempted: int  # files whose import finished, failures included
    loaded_files: int  # files from which at least one measurement was added
    added: int  # measurements added to the data manager
    diagnostics: tuple[LoadDiagnostic, ...]

    @property
    def needs_report(self) -> bool:
        """Whether the user should be told about problems with this request."""
        return bool(self.diagnostics) and self.outcome is not LoadOutcome.SHUTDOWN

    def summary(self) -> str:
        """One line for the status bar and the error report. Empty for ``SHUTDOWN``."""
        problems = len(self.diagnostics)
        match self.outcome:
            case LoadOutcome.SUCCESS:
                return f"Loaded {self.added} measurement(s) from {self.loaded_files} file(s)"
            case LoadOutcome.PARTIAL:
                return f"Loaded {self.loaded_files} of {self.total} file(s) – {problems} problem(s)"
            case LoadOutcome.FAILED if self.total:
                return f"None of the {self.total} file(s) could be loaded"
            case LoadOutcome.FAILED:
                return f"{problems} path(s) could not be loaded"
            case LoadOutcome.NOTHING_TO_LOAD if self.total:
                return f"No data found in {self.total} file(s)"
            case LoadOutcome.NOTHING_TO_LOAD:
                where = self.paths[0] if len(self.paths) == 1 else f"{len(self.paths)} items"
                return f"No loadable files found in {where}"
            case LoadOutcome.CANCELLED if self.total:
                return f"Loading cancelled – loaded {self.loaded_files} of {self.total} file(s)"
            case LoadOutcome.CANCELLED:
                return "Loading cancelled"
        return ""


def expand_paths(paths: list[str], cancel: threading.Event) -> tuple[list[str], list[LoadDiagnostic], bool]:
    """
    Turn the user's selection into the ordered list of files to import.

    Files are kept as given (dotfiles included). A folder contributes its immediate files, sorted by path, minus
    dot-prefixed names; subfolders aren't walked. A problem with one input or folder entry becomes a diagnostic for
    that path and the rest are still processed.

    :return: the files, the diagnostics, and whether discovery completed (False only if ``cancel`` was seen).
    """
    files: list[str] = []
    diagnostics: list[LoadDiagnostic] = []
    for path in paths:
        if cancel.is_set():
            return files, diagnostics, False
        try:
            # os.stat, not os.path.isdir/isfile: those return False on any OSError, which would turn
            # "Permission denied" into "Not found".
            mode = os.stat(path).st_mode
        except OSError as err:
            not_found = err.errno in (errno.ENOENT, errno.ENOTDIR)
            diagnostics.append(LoadDiagnostic(path, "Not found" if not_found else str(err)))
            continue
        if stat.S_ISDIR(mode):
            if not _scan_folder(path, cancel, files, diagnostics):
                return files, diagnostics, False
        elif stat.S_ISREG(mode):
            files.append(path)
        else:
            diagnostics.append(LoadDiagnostic(path, "Not a file or folder"))
    return files, diagnostics, True


def _scan_folder(folder: str, cancel: threading.Event, files: list[str], diagnostics: list[LoadDiagnostic]) -> bool:
    """Append the folder's eligible files to ``files``. Returns False if cancelled."""
    found = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:  # the iterator itself can raise partway through
                if cancel.is_set():
                    return False
                if entry.name.startswith("."):
                    continue
                try:
                    if entry.is_file():  # follows links; broken links and non-regular entries are skipped
                        found.append(entry.path)
                except OSError as err:
                    diagnostics.append(LoadDiagnostic(entry.path, str(err)))
    except OSError as err:
        # Either the folder couldn't be opened or listing failed partway: keep what was found.
        diagnostics.append(LoadDiagnostic(folder, str(err)))
    files.extend(sorted(found))
    return True
