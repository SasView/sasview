"""
Background loading of data files for the data explorer.

Each call to :meth:`DataLoadController.submit` (one "Load data" action or one drag and drop) becomes a
*request*: the list of files and folders the user picked, plus the state needed to load them and report back.

How a request is handled:

1. **Queued.** Requests run one at a time, in the order they were submitted. ``submit`` puts the new request
   at the end of the queue and starts it straight away if nothing else is loading.
2. **Started.** ``_startNextRequest`` makes it the active request and hands :func:`run_request` to a
   ``QThreadPool`` that has a single thread.
3. **Worker thread** (:func:`run_request`). First lists the files to load: folders are expanded to the
   files they contain (see :func:`sas.data_load_discovery.expand_paths`), then ``files_listed`` is emitted.
   Then each file is read with the sasdata ``Importer`` and ``file_done`` is emitted with what it produced.
   Finally ``worker_done`` is emitted, whatever happened.
4. **GUI thread.** The data manager may only be touched from the GUI thread, so the measurements read by the
   worker are added there. They are added ``INSERT_BATCH_SIZE`` at a time, and the event loop runs between
   batches, so a file with hundreds of measurements doesn't freeze the window.
5. **Finished.** Once the worker is done and everything it read has been added, ``request_finished`` is
   emitted once with a :class:`~sas.data_load_discovery.LoadResult`, and the next queued request starts.

The worker can read files faster than the GUI adds their measurements. To keep memory bounded, at most
``MAX_UNAPPLIED_FILES`` read files may be waiting to be added: the worker takes a *backlog slot* (a
semaphore) before reading each file and the GUI gives it back once the file's measurements have been added.

Cancelling sets the request's ``cancel`` event. The worker checks it between files, so the file being read
when the user cancels is still read and added. Python threads can't be stopped from outside.

The worker and the GUI communicate only through queued Qt signals, so every method of the controller runs
on the GUI thread. The only state shared with the worker is a request's ``cancel`` event and
``backlog_slots`` semaphore, both of which are thread-safe.
"""

import itertools
import logging
import threading
from collections import deque
from dataclasses import dataclass, field
from functools import partial

from PySide6.QtCore import QObject, Qt, QThreadPool, QTimer, Signal, Slot

from sasdata.data import SasMeasurement
from sasdata.data_io.importer import Importer

from sas.data_load_discovery import (
    LOADER_PATH,
    LoadDiagnostic,
    LoadOutcome,
    LoadResult,
    classify_outcome,
    expand_paths,
)
from sas.data_manager import NewDataManager as DataManager

logger = logging.getLogger(__name__)

# How many read files the worker may get ahead of the GUI before it waits.
MAX_UNAPPLIED_FILES = 4
# How many measurements are added to the data manager per event-loop turn.
INSERT_BATCH_SIZE = 20
# How often a worker waiting for a backlog slot checks for cancellation.
_SLOT_POLL_SECONDS = 0.1


def _new_backlog_slots() -> threading.BoundedSemaphore:
    return threading.BoundedSemaphore(MAX_UNAPPLIED_FILES)


@dataclass
class _FileBatch:
    """The measurements read from one file that haven't been added to the data manager yet."""

    path: str
    measurements: deque[SasMeasurement]
    added: int = 0


@dataclass
class LoadRequest:
    """One submit() call: what the user asked to load, and how far loading has got."""

    id: int
    paths: list[str]  # the files and folders as the user picked them
    # Set to ask the worker to stop before the next file.
    cancel: threading.Event = field(default_factory=threading.Event)
    # Limits how many read files may wait to be added. The worker takes a slot before reading a file and the
    # GUI releases it once the file has been dealt with. Bounded, so releasing a slot twice raises.
    backlog_slots: threading.BoundedSemaphore = field(default_factory=_new_backlog_slots)
    total: int | None = None  # number of files to read; None until the worker has listed them
    attempted: int = 0  # files whose import finished, failures included
    loaded_files: int = 0  # files from which at least one measurement was added
    added: int = 0  # measurements added to the data manager
    diagnostics: list[LoadDiagnostic] = field(default_factory=list)  # problems, reported at the end
    skipped: bool = False  # cancellation meant some files were never read
    worker_done: bool = False  # the worker has emitted worker_done
    pending: deque[_FileBatch] = field(default_factory=deque)  # read by the worker, not yet added

    def result(self, outcome: LoadOutcome) -> LoadResult:
        return LoadResult(
            id=self.id,
            paths=tuple(self.paths),
            outcome=outcome,
            total=self.total,
            attempted=self.attempted,
            loaded_files=self.loaded_files,
            added=self.added,
            diagnostics=tuple(self.diagnostics),
        )


class _WorkerSignals(QObject):
    """Signals the worker emits. They are connected as queued, so the slots run on the GUI thread."""

    # The folders have been expanded and the list of files to read is known.
    files_listed = Signal(int, object, object)  # request id, files, diagnostics
    # One file has been read, successfully or not.
    file_done = Signal(int, str, object, object)  # request id, path, measurements, diagnostics
    # The worker has finished, normally or not. Always emitted, exactly once.
    worker_done = Signal(int, bool)  # request id, skipped


def _describe(exc: BaseException) -> str:
    """Type and message of the exception."""
    message = str(exc)
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def _wait_for_slot(slots: threading.BoundedSemaphore, cancel: threading.Event) -> bool:
    """Wait until the GUI has room for another file. Returns False if cancelled while waiting."""
    while not cancel.is_set():
        if slots.acquire(timeout=_SLOT_POLL_SECONDS):
            return True
    return False


def run_request(req: LoadRequest, signals: _WorkerSignals) -> None:
    """Runs on the worker thread: list the files to load, then read them one by one."""
    skipped = False
    try:
        if req.cancel.is_set():  # cancelled after it was started, before the thread picked it up
            skipped = True
            return
        files, diagnostics, complete = expand_paths(req.paths, req.cancel)
        skipped = not complete
        signals.files_listed.emit(req.id, files, diagnostics)
        for path in files:
            if req.cancel.is_set() or not _wait_for_slot(req.backlog_slots, req.cancel):
                skipped = True
                break
            try:
                measurements, errors = Importer().import_data([path])
            except Exception as exc:  # the importer must never kill the request
                logger.exception("Importing %s failed", path)
                measurements, errors = [], [_describe(exc)]
            signals.file_done.emit(req.id, path, measurements, [LoadDiagnostic(path, e) for e in errors])
    except Exception as exc:
        logger.exception("Unexpected loader error")
        signals.file_done.emit(
            req.id, LOADER_PATH, [], [LoadDiagnostic(LOADER_PATH, f"Unexpected loader error: {_describe(exc)}")]
        )
    finally:
        signals.worker_done.emit(req.id, skipped)


class DataLoadController(QObject):
    """Loads files in the background, one request at a time. See the module docstring for the details."""

    request_started = Signal(int, object)  # id, paths
    request_progress = Signal(int, int, object)  # id, attempted, total (None while scanning)
    request_finished = Signal(object)  # LoadResult

    def __init__(self, data_manager: DataManager, parent: QObject | None = None):
        super().__init__(parent)
        self._data_manager = data_manager
        self._ids = itertools.count(1)
        self._queue: deque[LoadRequest] = deque()
        self._active: LoadRequest | None = None
        self._shutting_down = False

        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)

        self._signals = _WorkerSignals(self)
        queued = Qt.ConnectionType.QueuedConnection
        self._signals.files_listed.connect(self._onFilesListed, queued)
        self._signals.file_done.connect(self._onFileDone, queued)
        self._signals.worker_done.connect(self._onWorkerDone, queued)

        self._insert_timer = QTimer(self)
        self._insert_timer.setSingleShot(True)
        self._insert_timer.setInterval(0)
        self._insert_timer.timeout.connect(self._insertBatch)

    # Public interface

    def submit(self, paths: list[str]) -> int | None:
        """Queue the paths for loading. Returns the request id, or None."""
        paths = list(paths)
        if not paths or self._shutting_down:
            return None
        req = LoadRequest(next(self._ids), paths)
        self._queue.append(req)
        self._startNextRequest()
        return req.id

    def cancelAll(self) -> None:
        """Stops queued requests and ask the active to stop at its next check point."""
        queued, self._queue = self._queue, deque()
        if self._active is not None:
            self._active.cancel.set()
        for req in queued:
            req.skipped = True
            self._finalise(req)

    def isSettled(self) -> bool:
        return self._active is None and not self._queue

    def isIdle(self) -> bool:
        return self.isSettled() and self._pool.activeThreadCount() == 0

    def shutdown(self) -> None:
        """
        Stop accepting requests and abandon the current work.
        The worker thread exits.
        """
        if self._shutting_down:
            return
        self._shutting_down = True
        self.cancelAll()
        self._insert_timer.stop()
        req = self._active
        if req is not None:
            while req.pending:
                req.pending.popleft()
                req.backlog_slots.release()
            self._finaliseIfDone(req)

    # Running requests: everything below runs on the GUI thread

    def _startNextRequest(self):
        """Start the oldest queued request, unless one is already running."""
        if self._active is not None or not self._queue:
            return
        req = self._active = self._queue.popleft()
        self.request_started.emit(req.id, list(req.paths))
        self.request_progress.emit(req.id, 0, None)
        self._pool.start(partial(run_request, req, self._signals))

    def _activeRequest(self, req_id: int) -> LoadRequest | None:
        if self._active is not None and self._active.id == req_id:
            return self._active
        return None

    @Slot(int, object, object)
    def _onFilesListed(self, req_id: int, files: list[str], diagnostics: list[LoadDiagnostic]):
        """The number of files is known, so progress can be shown as a fraction from now on."""
        req = self._activeRequest(req_id)
        if req is None:
            return
        req.total = len(files)
        req.diagnostics.extend(diagnostics)
        if not self._shutting_down:
            self.request_progress.emit(req.id, req.attempted, req.total)

    @Slot(int, str, object, object)
    def _onFileDone(self, req_id: int, path: str, measurements: list, diagnostics: list[LoadDiagnostic]):
        """Queue the file's measurements to be added, or release its slot straight away if there are none."""
        req = self._activeRequest(req_id)
        if req is None:
            return
        # An unexpected worker error is reported under LOADER_PATH; no slot was taken for it.
        took_slot = path != LOADER_PATH
        if self._shutting_down:
            if took_slot:
                req.backlog_slots.release()
            return
        req.diagnostics.extend(diagnostics)
        if took_slot:
            req.attempted += 1
            self.request_progress.emit(req.id, req.attempted, req.total)
        if not measurements:
            if took_slot:
                req.backlog_slots.release()
            return
        req.pending.append(_FileBatch(path, deque(measurements)))
        if not self._insert_timer.isActive():
            self._insert_timer.start()

    @Slot()
    def _insertBatch(self):
        """Add up to INSERT_BATCH_SIZE measurements, then yield to the event loop."""
        req = self._active
        if req is None:
            return
        budget = INSERT_BATCH_SIZE
        while req.pending and budget:
            batch = req.pending[0]
            measurement = batch.measurements.popleft()
            budget -= 1
            try:
                self._data_manager.add_data(measurement)
            except Exception as exc:
                logger.exception("Could not add %s from %s", measurement.name, batch.path)
                req.diagnostics.append(
                    LoadDiagnostic(batch.path, f"Could not add {measurement.name}: {_describe(exc)}")
                )
            else:
                batch.added += 1
                req.added += 1
            if self._shutting_down:
                return
            if not batch.measurements:
                req.pending.popleft()
                req.loaded_files += batch.added > 0
                req.backlog_slots.release()
        if req.pending:
            self._insert_timer.start()
        else:
            self._finaliseIfDone(req)

    @Slot(int, bool)
    def _onWorkerDone(self, req_id: int, skipped: bool):
        req = self._activeRequest(req_id)
        if req is None:
            return
        req.worker_done = True
        req.skipped = req.skipped or skipped
        self._finaliseIfDone(req)

    def _finaliseIfDone(self, req: LoadRequest):
        if req is self._active and req.worker_done and not req.pending:
            self._finalise(req)

    def _finalise(self, req: LoadRequest):
        """Emit the request's single result and move on to the next request."""
        if req is self._active:
            self._active = None
        outcome = classify_outcome(
            shutting_down=self._shutting_down,
            skipped=req.skipped,
            total=req.total,
            added=req.added,
            has_diagnostics=bool(req.diagnostics),
        )
        if outcome is LoadOutcome.FAILED and not req.diagnostics:
            req.diagnostics.append(LoadDiagnostic(LOADER_PATH, "Loader stopped prematurely"))
        result = req.result(outcome)
        if result.needs_report:
            logger.warning("\n".join([result.summary(), *map(str, result.diagnostics)]))
        self.request_finished.emit(result)
        self._startNextRequest()
