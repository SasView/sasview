"""
Background data loading: the DataLoadController, NewDataExplorer's use of it, and the GuiManager status bar.

Workers are driven by gated fakes (see loader_scenarios.py), so each test decides when discovery and each
parse finish. Lifetime and shutdown tests run in a subprocess.
"""

import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from sasdata.data_io.importer import Importer

import sas
import sas.data_load_controller as loader_module
from sas.data_explorer_error_message import DataExplorerImportReport
from sas.data_explorer_tree import DataExplorerTree
from sas.data_load_controller import DataLoadController
from sas.data_load_discovery import LOADER_PATH, LoadDiagnostic, LoadOutcome
from sas.data_manager import NewDataManager
from sas.qtgui.MainWindow.UnitTesting import loader_scenarios
from sas.qtgui.MainWindow.UnitTesting.GuiManagerWorkspaceTest import MainWindow, build_gui_manager
from sas.qtgui.MainWindow.UnitTesting.loader_scenarios import FakeImporter, fake_measurement
from sas.refactored_data_explorer import NewDataExplorer

WAIT_MS = 5000

TWO_ENTRY_CANSAS = """<?xml version="1.0"?>
<SASroot version="1.1" xmlns="urn:cansas1d:1.1">
  <SASentry name="first"><Title>first</Title><Run>1</Run>
    <SASdata><Idata><Q unit="1/A">0.01</Q><I unit="1/cm">10</I><Idev unit="1/cm">1</Idev></Idata>
    <Idata><Q unit="1/A">0.02</Q><I unit="1/cm">9</I><Idev unit="1/cm">1</Idev></Idata></SASdata>
  </SASentry>
  <SASentry name="second"><Title>second</Title><Run>2</Run>
    <SASdata><Idata><Q unit="1/A">0.01</Q><I unit="1/cm">5</I><Idev unit="1/cm">1</Idev></Idata>
    <Idata><Q unit="1/A">0.02</Q><I unit="1/cm">4</I><Idev unit="1/cm">1</Idev></Idata></SASdata>
  </SASentry>
</SASroot>
"""


class Recorder:
    """Every controller signal, in order."""

    def __init__(self, controller: DataLoadController):
        self.events = []
        self.results = {}
        controller.request_started.connect(lambda req_id, paths: self.events.append(("started", req_id)))
        controller.request_progress.connect(lambda *args: self.events.append(("progress", *args)))
        controller.request_finished.connect(self._finished)

    def _finished(self, result):
        assert result.id not in self.results, "request finished twice"
        self.results[result.id] = result
        self.events.append(("finished", result.id))

    def order(self, kind):
        return [event[1] for event in self.events if event[0] == kind]

    def ids(self, req_id):
        return [event[0] for event in self.events if event[1] == req_id]


def names(data_manager):
    return [datum.name for datum in data_manager._all_data_entries]


@pytest.fixture
def importer(monkeypatch):
    fake = FakeImporter()
    monkeypatch.setattr(loader_module, "Importer", fake)
    yield fake
    fake.release()


@pytest.fixture
def data_manager(qapp):
    return NewDataManager()


@pytest.fixture
def controller(qtbot, data_manager, importer):
    controller = DataLoadController(data_manager)
    yield controller
    importer.release()
    controller.cancelAll()
    qtbot.waitUntil(controller.isIdle, timeout=WAIT_MS)


@pytest.fixture
def recorder(controller):
    return Recorder(controller)


@pytest.fixture
def gate_discovery(monkeypatch):
    """Holds discovery until the returned event is set, and records the threads it ran on."""
    gate, entered, threads = threading.Event(), threading.Event(), []
    real = loader_module.expand_paths

    def expand_paths(paths, cancel):
        threads.append(threading.current_thread())
        entered.set()
        assert gate.wait(WAIT_MS / 1000)
        return real(paths, cancel)

    monkeypatch.setattr(loader_module, "expand_paths", expand_paths)
    gate.entered, gate.threads = entered, threads
    yield gate
    gate.set()


def wait_finished(qtbot, recorder, *ids):
    qtbot.waitUntil(lambda: all(req_id in recorder.results for req_id in ids), timeout=WAIT_MS)
    return [recorder.results[req_id] for req_id in ids]


def wait_parsing(qtbot, importer, path):
    qtbot.waitUntil(lambda: path in importer.calls, timeout=WAIT_MS)


class DataLoadControllerTest:
    def testThreadsAndRequestOrder(self, qtbot, controller, recorder, importer, data_manager, tmp_path,
                                   gate_discovery, monkeypatch):
        gate_discovery.set()
        add_threads = []
        real_add = data_manager.add_data
        monkeypatch.setattr(data_manager, "add_data",
                            lambda datum: (add_threads.append(threading.current_thread()), real_add(datum)))
        a = importer.add(tmp_path / "a.txt", [fake_measurement("a1"), fake_measurement("a2")])
        b = importer.add(tmp_path / "b.txt", [fake_measurement("b1")], gated=True)
        c = importer.add(tmp_path / "c.txt", [fake_measurement("c1")])

        ids = [controller.submit([a]), controller.submit([b]), controller.submit([c])]
        wait_parsing(qtbot, importer, b)
        importer.release()
        results = wait_finished(qtbot, recorder, *ids)

        assert recorder.order("started") == ids
        assert recorder.order("finished") == ids
        assert [r.outcome for r in results] == [LoadOutcome.SUCCESS] * 3
        assert names(data_manager) == ["a1", "a2", "b1", "c1"]
        main = threading.main_thread()
        assert main not in gate_discovery.threads and main not in importer.threads
        assert set(add_threads) == {main}

    def testSlowScanAndSlowParseKeepTheGuiResponsive(self, qtbot, controller, recorder, importer, data_manager,
                                                     tmp_path, gate_discovery):
        a = importer.add(tmp_path / "a.txt", [fake_measurement("a1")])
        b = importer.add(tmp_path / "b.txt", [fake_measurement("b1")], gated=True)
        ticks = []
        timer = QTimer()
        timer.timeout.connect(lambda: ticks.append(1))
        timer.start(20)

        started = time.perf_counter()
        req_id = controller.submit([a, b])
        assert time.perf_counter() - started < 0.5
        assert recorder.events == [("started", req_id), ("progress", req_id, 0, None)]
        assert gate_discovery.entered.wait(WAIT_MS / 1000)
        qtbot.wait(200)
        assert len(ticks) >= 5 and data_manager._all_data_entries == []

        # The first file shows while the second is still being parsed
        gate_discovery.set()
        qtbot.waitUntil(lambda: names(data_manager) == ["a1"], timeout=WAIT_MS)
        assert not controller.isSettled()
        importer.release()
        (result,) = wait_finished(qtbot, recorder, req_id)
        assert result.outcome is LoadOutcome.SUCCESS and (result.total, result.attempted, result.added) == (2, 2, 2)
        assert [e for e in recorder.events if e[0] == "progress"] == [
            ("progress", req_id, 0, None), ("progress", req_id, 0, 2),
            ("progress", req_id, 1, 2), ("progress", req_id, 2, 2)]

    def testCancelRetiresQueuedRequestsFirst(self, qtbot, controller, recorder, importer, data_manager, tmp_path):
        a = importer.add(tmp_path / "a.txt", [fake_measurement("a1")], gated=True)
        b = importer.add(tmp_path / "b.txt", [fake_measurement("b1")])
        id_a = controller.submit([a])
        wait_parsing(qtbot, importer, a)
        id_b, id_c = controller.submit([b]), controller.submit([b])

        controller.cancelAll()
        retired = wait_finished(qtbot, recorder, id_b, id_c)
        assert id_a not in recorder.results
        importer.release()
        (result_a,) = wait_finished(qtbot, recorder, id_a)

        assert recorder.order("finished") == [id_b, id_c, id_a]
        assert [r.outcome for r in retired] == [LoadOutcome.CANCELLED] * 2
        # Retired before dispatch: no started or progress signals, nothing scanned or imported
        assert recorder.ids(id_b) == recorder.ids(id_c) == ["finished"]
        assert importer.calls == [a]
        # The cancel arrived during A's last parse, so A is complete and keeps its file
        assert result_a.outcome is LoadOutcome.SUCCESS and names(data_manager) == ["a1"]

        # New requests still work
        (result,) = wait_finished(qtbot, recorder, controller.submit([b]))
        assert result.outcome is LoadOutcome.SUCCESS

    def testCancelBeforeStart(self, qtbot, controller, recorder, importer, tmp_path, gate_discovery):
        gate_discovery.set()
        a = importer.add(tmp_path / "a.txt", [fake_measurement("a1")])
        # request_started is emitted before the worker is started
        controller.request_started.connect(controller.cancelAll)

        (result,) = wait_finished(qtbot, recorder, controller.submit([a]))

        assert result.outcome is LoadOutcome.CANCELLED and result.total is None
        assert gate_discovery.threads == [] and importer.calls == []
        assert result.summary() == "Loading cancelled"

    def testCancelDuringDiscovery(self, qtbot, controller, recorder, importer, tmp_path, gate_discovery):
        a = importer.add(tmp_path / "a.txt", [fake_measurement("a1")])
        req_id = controller.submit([tmp_path, a])
        assert gate_discovery.entered.wait(WAIT_MS / 1000)

        controller.cancelAll()
        gate_discovery.set()
        (result,) = wait_finished(qtbot, recorder, req_id)

        assert result.outcome is LoadOutcome.CANCELLED and importer.calls == []

    def testCancelBetweenFiles(self, qtbot, controller, recorder, importer, data_manager, tmp_path):
        a = importer.add(tmp_path / "a.txt", [fake_measurement("a1")], gated=True)
        b = importer.add(tmp_path / "b.txt", [fake_measurement("b1")])
        req_id = controller.submit([a, b])
        wait_parsing(qtbot, importer, a)

        controller.cancelAll()
        importer.release()
        (result,) = wait_finished(qtbot, recorder, req_id)

        assert result.outcome is LoadOutcome.CANCELLED
        assert importer.calls == [a] and names(data_manager) == ["a1"]
        assert result.summary() == "Loading cancelled – loaded 1 of 2 file(s)"

    def testCancelAfterCompletionChangesNothing(self, qtbot, controller, recorder, importer, tmp_path):
        (result,) = wait_finished(qtbot, recorder, controller.submit([importer.add(tmp_path / "a.txt")]))
        events = list(recorder.events)

        controller.cancelAll()
        qtbot.wait(50)

        assert recorder.events == events and result.outcome is LoadOutcome.NOTHING_TO_LOAD

    def testCreditsBalanceAfterCancel(self, qtbot, controller, recorder, importer, data_manager, tmp_path,
                                      monkeypatch):
        monkeypatch.setattr(loader_module, "MAX_UNAPPLIED_FILES", 2)
        monkeypatch.setattr(loader_module, "INSERT_BATCH_SIZE", 1)
        requests, unapplied = [], []
        controller.request_started.connect(lambda *_: requests.append(controller._active))
        real_add = data_manager.add_data
        monkeypatch.setattr(data_manager, "add_data",
                            lambda datum: (unapplied.append(len(controller._active.pending)), real_add(datum)))
        paths = [importer.add(tmp_path / f"f{i}.txt", [fake_measurement(f"f{i}.{j}") for j in range(3)],
                              gated=(i == 3)) for i in range(6)]

        req_id = controller.submit(paths)
        wait_parsing(qtbot, importer, paths[3])
        controller.cancelAll()
        importer.release()
        (result,) = wait_finished(qtbot, recorder, req_id)

        assert result.outcome is LoadOutcome.CANCELLED
        # A bounded semaphore would have raised on an extra release; none may be missing either
        assert requests[0].backlog_slots._value == 2
        assert max(unapplied) <= 2
        assert names(data_manager)[-1] == "f3.2"  # the file being parsed at cancel is kept

        (again,) = wait_finished(qtbot, recorder, controller.submit(paths[:4]))
        assert again.outcome is LoadOutcome.SUCCESS and requests[1].backlog_slots._value == 2

    def testFilesWithoutMeasurementsDoNotStall(self, qtbot, controller, recorder, importer, tmp_path,
                                              monkeypatch):
        monkeypatch.setattr(loader_module, "MAX_UNAPPLIED_FILES", 2)
        paths = [importer.add(tmp_path / f"f{i}.txt", errors=["unreadable"] if i % 2 else [])
                 for i in range(6)]

        (result,) = wait_finished(qtbot, recorder, controller.submit(paths))

        assert result.outcome is LoadOutcome.FAILED
        assert (result.total, result.attempted, result.added) == (6, 6, 0)
        assert [d.path for d in result.diagnostics] == paths[1::2]

    def testFileWithoutDataIsNothingToLoad(self, qtbot, controller, recorder, importer, tmp_path):
        (result,) = wait_finished(qtbot, recorder, controller.submit([importer.add(tmp_path / "a.txt")]))

        assert result.outcome is LoadOutcome.NOTHING_TO_LOAD
        assert result.summary() == "No data found in 1 file(s)" and not result.needs_report

    def testSubmitCopiesItsInputAndIgnoresAnEmptySelection(self, qtbot, controller, recorder, importer, tmp_path):
        assert controller.submit([]) is None and recorder.events == []
        paths = [importer.add(tmp_path / "a.txt")]

        req_id = controller.submit(paths)
        paths.append("changed")
        (result,) = wait_finished(qtbot, recorder, req_id)

        assert result.paths == (str(tmp_path / "a.txt"),)

    def testResultIsASnapshot(self, qtbot, controller, recorder, importer, tmp_path):
        requests = []
        controller.request_started.connect(lambda *_: requests.append(controller._active))
        (result,) = wait_finished(qtbot, recorder, controller.submit([str(tmp_path / "missing")]))

        requests[0].diagnostics.append(LoadDiagnostic("late", "change"))
        requests[0].added = 10

        assert result.diagnostics == (LoadDiagnostic(str(tmp_path / "missing"), "Not found"),)
        assert result.added == 0
        assert result.summary() == "1 path(s) could not be loaded"

    def testWorkerStoppingBeforeDiscoveryFails(self, qtbot, controller, recorder, importer, tmp_path, monkeypatch):
        class Stop(BaseException):
            pass

        def expand_paths(paths, cancel):
            raise Stop()

        real_expand_paths, real_start = loader_module.expand_paths, controller._pool.start
        monkeypatch.setattr(loader_module, "expand_paths", expand_paths)
        # Run the worker inline: a BaseException escaping into a pool thread would only be printed by Qt.
        monkeypatch.setattr(controller._pool, "start", lambda work: pytest.raises(Stop, work))

        (result,) = wait_finished(qtbot, recorder, controller.submit([str(tmp_path)]))

        assert result.outcome is LoadOutcome.FAILED
        assert result.diagnostics == (LoadDiagnostic(LOADER_PATH, "Loader stopped prematurely"),)

        monkeypatch.setattr(loader_module, "expand_paths", real_expand_paths)
        monkeypatch.setattr(controller._pool, "start", real_start)
        (again,) = wait_finished(qtbot, recorder, controller.submit([importer.add(tmp_path / "a.txt")]))
        assert again.outcome is LoadOutcome.NOTHING_TO_LOAD

    def testUnexpectedLoaderErrorIsReportedOnce(self, qtbot, controller, recorder, tmp_path, monkeypatch):
        def expand_paths(paths, cancel):
            raise RuntimeError("boom")

        monkeypatch.setattr(loader_module, "expand_paths", expand_paths)

        (result,) = wait_finished(qtbot, recorder, controller.submit([str(tmp_path)]))

        assert result.outcome is LoadOutcome.FAILED
        assert result.diagnostics == (LoadDiagnostic(LOADER_PATH, "Unexpected loader error: RuntimeError: boom"),)

    def testImporterExceptionKeepsItsTypeAndTraceback(self, qtbot, controller, recorder, importer, tmp_path,
                                                      monkeypatch, caplog):
        path = importer.add(tmp_path / "a.txt")

        def import_data(files):
            raise KeyError()  # str() of this is empty

        monkeypatch.setattr(importer, "import_data", import_data)
        with caplog.at_level(logging.WARNING, logger=loader_module.__name__):
            (result,) = wait_finished(qtbot, recorder, controller.submit([path]))

        assert result.outcome is LoadOutcome.FAILED
        assert result.diagnostics == (LoadDiagnostic(path, "KeyError"),)
        (logged,) = [r for r in caplog.records if r.exc_info]
        assert logged.exc_info[0] is KeyError and path in logged.getMessage()

    def testRealMultiMeasurementFileWithAMissingPath(self, qtbot, controller, recorder, data_manager, tmp_path,
                                                     monkeypatch, caplog):
        monkeypatch.setattr(loader_module, "Importer", Importer)
        xml = tmp_path / "two.xml"
        xml.write_text(TWO_ENTRY_CANSAS)
        missing = str(tmp_path / "missing.xml")

        with caplog.at_level(logging.WARNING, logger=loader_module.__name__):
            (result,) = wait_finished(qtbot, recorder, controller.submit([str(xml), missing]))

        assert result.outcome is LoadOutcome.PARTIAL
        assert names(data_manager) == ["first", "second"]
        assert result.diagnostics == (LoadDiagnostic(missing, "Not found"),)
        assert result.summary() == "Loaded 1 of 1 file(s) – 1 problem(s)"
        (record,) = [r for r in caplog.records if r.name == loader_module.__name__]
        assert record.getMessage() == f"{result.summary()}\n{missing}: Not found"

    def testAddFailurePartwayThroughAFile(self, qtbot, controller, recorder, importer, data_manager, tmp_path,
                                          monkeypatch):
        path = importer.add(tmp_path / "a.txt", [fake_measurement(n) for n in ("m1", "m2", "m3")],
                            errors=["odd header"])
        real_add = data_manager.add_data

        def add_data(datum):
            if datum.name == "m2":
                raise ValueError("rejected")
            real_add(datum)

        monkeypatch.setattr(data_manager, "add_data", add_data)
        (result,) = wait_finished(qtbot, recorder, controller.submit([path]))

        assert result.outcome is LoadOutcome.PARTIAL
        assert names(data_manager) == ["m1", "m3"]
        assert result.diagnostics == (LoadDiagnostic(path, "odd header"),
                                      LoadDiagnostic(path, "Could not add m2: ValueError: rejected"))
        assert (result.added, result.loaded_files) == (2, 1)


class NewDataExplorerLoadTest:
    @pytest.fixture
    def explorer(self, qtbot, data_manager, controller):
        explorer = NewDataExplorer(data_manager, controller, None)
        qtbot.addWidget(explorer)
        explorer.show()
        return explorer

    @staticmethod
    def reports(explorer):
        return [r for r in explorer.findChildren(DataExplorerImportReport) if r.isVisible()]

    @staticmethod
    def drop(explorer, *urls):
        mime = QMimeData()
        mime.setUrls([QUrl(url) for url in urls])
        event = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                           Qt.KeyboardModifier.NoModifier)
        explorer.dropEvent(event)

    def testLoadPathsSubmits(self, qtbot, explorer, recorder, importer, tmp_path):
        assert explorer.loadPaths([]) is None and recorder.events == []
        path = importer.add(tmp_path / "a.txt")

        req_id = explorer.loadPaths([path])

        assert recorder.events[0] == ("started", req_id)
        wait_finished(qtbot, recorder, req_id)

    def testDropSubmitsLocalPathsOnly(self, qtbot, explorer, recorder, importer, tmp_path):
        self.drop(explorer, "https://example.com/a.txt")
        assert recorder.events == []

        path = importer.add(tmp_path / "a.txt")
        self.drop(explorer, "https://example.com/a.txt", QUrl.fromLocalFile(path).toString())
        (result,) = wait_finished(qtbot, recorder, 1)
        assert [Path(p) for p in result.paths] == [Path(path)]

    def testFailingRequestsGetSeparateNonModalReports(self, qtbot, explorer, recorder, importer, data_manager,
                                                       tmp_path):
        missing = [str(tmp_path / f"missing{i}") for i in range(8)]
        first = explorer.loadPaths(missing[:1])
        wait_finished(qtbot, recorder, first)
        (report,) = self.reports(explorer)
        assert not report.isModal() and report.windowModality() == Qt.WindowModality.NonModal
        assert QApplication.activeModalWidget() is None
        assert report.textFormat() == Qt.TextFormat.PlainText
        assert report.text() == f"1 path(s) could not be loaded\n\n{missing[0]}: Not found"
        assert report.detailedText() == ""  # nothing left out, so no "Show Details..." button

        # With the report open, more files can be loaded and another failure gets its own report
        good = importer.add(tmp_path / "good.txt", [fake_measurement("good")])
        wait_finished(qtbot, recorder, explorer.loadPaths([good]), explorer.loadPaths(missing[1:]))
        assert names(data_manager) == ["good"]
        older, newer = self.reports(explorer)
        assert older is report
        assert newer.pos() == report.pos() + explorer.REPORT_OFFSET
        assert newer.text().startswith("7 path(s) could not be loaded\n\n")
        assert newer.text().endswith("… and 2 more (see details)")
        assert newer.detailedText() == "\n".join(f"{path}: Not found" for path in missing[1:])
        assert newer.icon() == QMessageBox.Icon.Critical

    def testNoReportWithoutProblems(self, qtbot, explorer, recorder, importer, tmp_path):
        empty = tmp_path / "empty"
        empty.mkdir()
        good = importer.add(tmp_path / "good.txt", [fake_measurement("good")])

        results = wait_finished(qtbot, recorder, explorer.loadPaths([str(empty)]), explorer.loadPaths([good]))

        assert [r.outcome for r in results] == [LoadOutcome.NOTHING_TO_LOAD, LoadOutcome.SUCCESS]
        assert self.reports(explorer) == []

    def testTreeObserverFailureKeepsTheMeasurement(self, qtbot, data_manager, controller, recorder, importer,
                                                    tmp_path, monkeypatch):
        """Records current behaviour: a failing tree observer leaves the measurement in the data manager
        without a row. If the data manager starts reporting observer failures, this test changes on purpose."""
        real_add_to_table = DataExplorerTree.addToTable

        def add_to_table(tree, datum):
            if datum.name == "bad":
                raise RuntimeError("cannot show")
            real_add_to_table(tree, datum)

        monkeypatch.setattr(DataExplorerTree, "addToTable", add_to_table)
        explorer = NewDataExplorer(data_manager, controller, None)
        qtbot.addWidget(explorer)
        path = importer.add(tmp_path / "a.txt", [fake_measurement(n) for n in ("m1", "bad", "m3")])

        with qtbot.capture_exceptions() as exceptions:
            (result,) = wait_finished(qtbot, recorder, explorer.loadPaths([path]))

        assert [str(exc) for _, exc, _ in exceptions] == ["cannot show"]
        assert names(data_manager) == ["m1", "bad", "m3"]
        rows = [explorer.tree_view.topLevelItem(i).text(0) for i in range(explorer.tree_view.dataItemCount())]
        assert rows == ["m1", "m3"]
        assert result.outcome is LoadOutcome.SUCCESS and result.added == 3


class GuiManagerLoadProgressTest:
    @pytest.fixture
    def gui(self, qtbot, importer):
        window = MainWindow()
        qtbot.addWidget(window)
        window.show()
        gui = build_gui_manager(window)
        yield gui
        importer.release()
        gui._load_controller.cancelAll()
        qtbot.waitUntil(gui._load_controller.isIdle, timeout=WAIT_MS)

    def testProgressAndStatus(self, qtbot, gui, importer, tmp_path):
        controller, progress = gui._load_controller, gui.progress
        recorder = Recorder(controller)
        a = importer.add(tmp_path / "a.txt", [fake_measurement("a1")], gated=True)
        b = importer.add(tmp_path / "b.txt", errors=["unreadable"])
        at_finish = []
        req_id = controller.submit([a, b])
        # Connected after GuiManager's slot, so this sees the bar as GuiManager left it
        controller.request_finished.connect(
            lambda result: at_finish.append((progress.isVisible(), progress.minimum(), progress.maximum())))

        # Scanning: busy mode without a percentage
        assert progress.isVisible() and (progress.minimum(), progress.maximum()) == (0, 0)
        assert not progress.isTextVisible()
        assert gui.statusLabel.text() == "Scanning 2 items…"

        wait_parsing(qtbot, importer, a)
        qtbot.waitUntil(lambda: progress.maximum() == 100, timeout=WAIT_MS)
        assert progress.value() == 0 and progress.isTextVisible()
        assert gui.statusLabel.text() == "Loading 2 file(s): 0 read"
        importer.release()
        (result,) = wait_finished(qtbot, recorder, req_id)

        assert at_finish == [(False, 0, 100)]
        assert gui.statusLabel.text() == result.summary() == "Loaded 1 of 2 file(s) – 1 problem(s)"

    def testFolderStatusShowsTheFilesFoundInIt(self, qtbot, gui, importer, tmp_path):
        controller = gui._load_controller
        recorder = Recorder(controller)
        folder = tmp_path / "run"
        folder.mkdir()
        held = importer.add(folder / "a.txt", gated=True)
        for name in ("b.txt", "c.txt"):
            importer.add(folder / name)

        req_id = controller.submit([str(folder) + os.sep])
        assert gui.statusLabel.text() == "Scanning run…"
        wait_parsing(qtbot, importer, held)
        qtbot.waitUntil(lambda: gui.statusLabel.text() == "Loading 3 file(s): 0 read", timeout=WAIT_MS)

        importer.release()
        wait_finished(qtbot, recorder, req_id)

    def testNothingToLoadStaysBusy(self, qtbot, gui, tmp_path):
        controller, progress = gui._load_controller, gui.progress
        recorder = Recorder(controller)
        seen = []
        controller.request_progress.connect(
            lambda *args: seen.append((args[2], progress.maximum(), progress.isTextVisible())))
        req_id = controller.submit([str(tmp_path)])

        wait_finished(qtbot, recorder, req_id)

        # Busy mode while scanning and for a zero total; never a percentage
        assert seen == [(None, 0, False), (0, 0, False)]
        assert not progress.isVisible()
        assert gui.statusLabel.text() == f"No loadable files found in {tmp_path}"

    def testRequestRetiredBeforeDispatchLeavesTheBarAlone(self, qtbot, gui, importer, tmp_path):
        controller, progress = gui._load_controller, gui.progress
        recorder = Recorder(controller)
        a = importer.add(tmp_path / "a.txt", gated=True)
        id_a = controller.submit([a])
        wait_parsing(qtbot, importer, a)
        qtbot.waitUntil(lambda: progress.maximum() == 100, timeout=WAIT_MS)
        id_b = controller.submit([a])

        controller.cancelAll()
        wait_finished(qtbot, recorder, id_b)

        assert progress.isVisible() and progress.maximum() == 100
        importer.release()
        wait_finished(qtbot, recorder, id_a)
        assert not progress.isVisible()


class DataLoaderLifetimeTest:
    """Each scenario runs in its own process, which must exit cleanly: a signal exit (e.g. a segfault at
    teardown) fails the test."""

    @pytest.mark.parametrize("scenario", sorted(loader_scenarios.SCENARIOS))
    def testScenario(self, scenario):
        # Make the child import the same sas package as this process
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(Path(sas.__file__).parents[1]),
                                                          env.get("PYTHONPATH")]))
        env.setdefault("QT_QPA_PLATFORM", "offscreen")

        done = subprocess.run([sys.executable, "-m", loader_scenarios.__name__, scenario], env=env,
                              capture_output=True, text=True, timeout=60)

        assert done.returncode == loader_scenarios.EXIT_OK, done.stderr
        observations = json.loads(done.stdout.strip().splitlines()[-1])
        assert isinstance(observations, dict)
