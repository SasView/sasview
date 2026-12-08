"""
Background loading of data files for the data explorer.
"""

import itertools
import logging
import threading
from collections import deque
from dataclasses import dataclass, field
from functools import partial

from PySide6.QtCore import QObject, Qt, QThreadPool, QTimer, Signal, Slot

import sasdata.data_io.importers  # noqa: F401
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

# How many parsed files the worker may get ahead of the GUI before it waits.
MAX_UNAPPLIED_FILES = 4
# How many measurements are added to the data manager per event-loop turn.
INSERT_BATCH_SIZE = 20
# How often a worker waiting for a credit checks for cancellation.
_CREDIT_POLL_SECONDS = 0.1


def _new_credits() -> threading.BoundedSemaphore:
    return threading.BoundedSemaphore(MAX_UNAPPLIED_FILES)


@dataclass
class _FileBatch:
    path: str
    measurements: deque[SasMeasurement]
    added: int = 0


@dataclass
class LoadRequest:
    """A request's state."""

    id: int
    paths: list[str]
    cancel: threading.Event = field(default_factory=threading.Event)
    credits: threading.BoundedSemaphore = field(default_factory=_new_credits)
    total: int | None = None
    attempted: int = 0
    loaded_files: int = 0
    added: int = 0
    diagnostics: list[LoadDiagnostic] = field(default_factory=list)
    skipped: bool = False
    worker_done: bool = False
    pending: deque[_FileBatch] = field(default_factory=deque)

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
    discovered = Signal(int, object, object)  # request id, files, diagnostics
    file_done = Signal(int, str, object, object)  # request id, path, measurements, diagnostics
    worker_done = Signal(int, bool)  # request id, skipped


def _describe(exc: BaseException) -> str:
    """The exception's type and message. The message alone can be empty, e.g. for ``KeyError()``."""
    message = str(exc)
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def _acquire(credits: threading.BoundedSemaphore, cancel: threading.Event) -> bool:
    """Wait for a credit, giving up if the request is cancelled."""
    while not cancel.is_set():
        if credits.acquire(timeout=_CREDIT_POLL_SECONDS):
            return True
    return False


def run_request(req: LoadRequest, signals: _WorkerSignals) -> None:
    """The worker: discover and parse the files."""
    skipped = False
    try:
        if req.cancel.is_set():  # cancelled after dispatch, before starting
            skipped = True
            return
        files, diagnostics, complete = expand_paths(req.paths, req.cancel)
        skipped = not complete
        signals.discovered.emit(req.id, files, diagnostics)
        for path in files:
            if req.cancel.is_set() or not _acquire(req.credits, req.cancel):
                skipped = True
                break
            try:
                measurements, errors = Importer().import_data([path])
            except Exception as exc:  # the importer must never kill the request
                logger.exception("Importing %s failed", path)
                measurements, errors = [], [_describe(exc)]
            # A file that started parsing retains its results, even on cancel.
            signals.file_done.emit(req.id, path, measurements, [LoadDiagnostic(path, e) for e in errors])
    except Exception as exc:
        logger.exception("Unexpected loader error")
        signals.file_done.emit(
            req.id, LOADER_PATH, [], [LoadDiagnostic(LOADER_PATH, f"Unexpected loader error: {_describe(exc)}")]
        )
    finally:
        signals.worker_done.emit(req.id, skipped)


class DataLoadController(QObject):
    """Loads files in the background, one at a time"""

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
        self._signals.discovered.connect(self._onDiscovered, queued)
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
        self._dispatchNext()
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
        """Settled, and the worker thread has exited."""
        return self.isSettled() and self._pool.activeThreadCount() == 0

    def shutdown(self) -> None:
        """
        Stop accepting requests and abandon the current work. The worker thread exits at its next check for
        cancellation; :meth:`isIdle` tells when it has.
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
                req.credits.release()
            # If the worker has already finished, nothing else will finalise the request.
            self._finaliseIfDone(req)

    # Request lifecycle

    def _dispatchNext(self):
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
    def _onDiscovered(self, req_id: int, files: list[str], diagnostics: list[LoadDiagnostic]):
        req = self._activeRequest(req_id)
        if req is None:
            return
        req.total = len(files)
        req.diagnostics.extend(diagnostics)
        if not self._shutting_down:
            self.request_progress.emit(req.id, req.attempted, req.total)

    @Slot(int, str, object, object)
    def _onFileDone(self, req_id: int, path: str, measurements: list, diagnostics: list[LoadDiagnostic]):
        req = self._activeRequest(req_id)
        if req is None:
            return
        took_credit = path != LOADER_PATH
        if self._shutting_down:
            if took_credit:
                req.credits.release()
            return
        req.diagnostics.extend(diagnostics)
        if took_credit:
            req.attempted += 1
            self.request_progress.emit(req.id, req.attempted, req.total)
        if not measurements:
            if took_credit:
                req.credits.release()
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
                req.credits.release()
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
        self._dispatchNext()
