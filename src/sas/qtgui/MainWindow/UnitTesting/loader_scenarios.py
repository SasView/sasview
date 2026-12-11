"""
Test doubles for the background data loader, and the lifetime and shutdown scenarios that
DataLoadControllerTest runs in a subprocess (a crash during teardown would otherwise be hidden by the
Linux GUI job, which ignores segfaults).

Run a scenario with ``python -m sas.qtgui.MainWindow.UnitTesting.loader_scenarios <name>``. It drives its
own timeline with QTimers, prints its observations as one JSON line and exits with EXIT_OK if every check
passed, EXIT_FAILED if one failed (details on stderr), or EXIT_HUNG if the watchdog fired.
"""

import json
import logging
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

EXIT_OK, EXIT_FAILED, EXIT_HUNG = 0, 1, 2
GATE_TIMEOUT_S = 10
WATCHDOG_MS = 20000


def fake_measurement(name: str) -> SimpleNamespace:
    """Enough of a measurement for the data manager and the explorer tree."""
    return SimpleNamespace(name=name, formatName=name)


class FakeImporter:
    """
    Replaces ``sas.data_load_controller.Importer``. Each file's result is scripted with :meth:`add`, which
    also creates the file so the real discovery finds it. A gated file's import waits until it is released.
    """

    def __init__(self):
        self.results: dict[str, tuple[list, list[str]]] = {}
        self.gates: dict[str, threading.Event] = {}
        self.calls: list[str] = []
        # The threads import_data ran on, so tests can check that importing never happens on the GUI thread.
        self.threads: set[threading.Thread] = set()

    def add(self, path: Path, measurements=(), errors=(), gated=False) -> str:
        path.touch()
        key = str(path)
        self.results[key] = (list(measurements), list(errors))
        if gated:
            self.gates[key] = threading.Event()
        return key

    def release(self, path: str | None = None):
        for key, gate in self.gates.items():
            if path is None or key == path:
                gate.set()

    def __call__(self):
        # Stands in for the Importer class: Importer() gives the object whose import_data is called.
        return self

    def import_data(self, files: list[str]):
        (path,) = files
        self.calls.append(path)
        self.threads.add(threading.current_thread())
        gate = self.gates.get(path)
        if gate is not None and not gate.wait(GATE_TIMEOUT_S):
            raise TimeoutError(f"gate for {path} was never released")
        measurements, errors = self.results.get(path, ([], []))
        return list(measurements), list(errors)


# Scenarios


class Scenario:
    """The application, a GuiManager with a gated fake importer, and the bookkeeping for one scenario."""

    def __init__(self, folder: Path):
        from PySide6.QtCore import QTimer

        import sas.data_load_controller as loader_module
        import sas.qtgui.MainWindow.GuiManager as GuiManagerModule
        from sas.qtgui.MainWindow.UnitTesting.GuiManagerWorkspaceTest import MainWindow, build_gui_manager

        self.gui_module = GuiManagerModule

        class ScenarioWindow(MainWindow):
            def closeEvent(self, event):
                event.setAccepted(gui.quitApplication())

        self.folder = folder
        self.loader_module = loader_module
        self.importer = FakeImporter()
        loader_module.Importer = self.importer
        self.answer = True
        self.dialogs = 0
        self.restarts = 0
        self.failures: list[str] = []
        self.observations: dict = {}

        def hidable_dialog(*args, **kwargs):
            self.dialogs += 1
            return SimpleNamespace(result=self.answer, ask_again=True)

        GuiManagerModule.hidable_dialog = hidable_dialog
        GuiManagerModule.reactor = mock.MagicMock()
        GuiManagerModule.restart_main = self._restart

        self.window = ScenarioWindow()
        self.window.show()
        gui = self.gui = build_gui_manager(self.window)
        gui.saveCustomConfig = mock.MagicMock()
        self.closes = 0
        gui.communicator.closeSignal.connect(self._closed)
        self.controller = gui._load_controller
        self.results = []
        self.controller.request_finished.connect(self.results.append)
        self.timer = QTimer

    def _restart(self):
        self.restarts += 1

    def _closed(self):
        self.closes += 1

    def at(self, ms: int, action):
        self.timer.singleShot(ms, action)

    def check(self, condition: bool, message: str):
        if not condition:
            self.failures.append(message)

    def file(self, name: str, count=1, gated=False) -> str:
        return self.importer.add(self.folder / name, [fake_measurement(f"{name}#{i}") for i in range(count)],
                                 gated=gated)

    @property
    def outcomes(self) -> list[str]:
        return [result.outcome.name for result in self.results]


def quit_while_parsing(s: Scenario, finish):
    """Declining leaves the load alone; accepting waits for the held parse with the GUI responsive, then the
    close sequence runs exactly once."""
    held = s.file("held.txt", gated=True)
    ticks = []
    ticker = s.timer(s.window)
    ticker.timeout.connect(lambda: ticks.append(1))
    ticker.start(50)
    s.controller.submit([held])

    def decline():
        s.answer = False
        s.check(s.gui.quitApplication() is False, "declined quit returned True")
        s.check(s.controller.submit([s.file("queued.txt")]) is not None, "declined quit stopped the loader")

    def accept():
        s.answer = True
        s.check(s.gui.quitApplication() is False, "quit didn't wait for the loader")
        dialog = s.gui._waiting_dialog
        s.check(dialog is not None and dialog.isVisible(), "no waiting indicator")
        s.check(s.gui.statusLabel.text() == "SasView is closing", "no closing status")
        s.check(s.gui.quitApplication() is False and s.dialogs == 2, "a second quit wasn't ignored")
        s.check(s.controller.submit([held]) is None, "submit accepted while closing")
        ticks.clear()

    def user_closes_indicator():
        s.gui._waiting_dialog.close()

    def release():
        s.check(len(ticks) >= 30, f"GUI timer stalled while waiting: {len(ticks)} ticks")
        s.check(s.closes == 0 and s.window.isVisible(), "closed before the loader drained")
        s.importer.release()

    def done():
        s.observations.update(closes=s.closes, outcomes=s.outcomes, restarts=s.restarts)
        s.check(s.closes == 1 and s.gui.saveCustomConfig.call_count == 1, "close sequence didn't run once")
        s.check(not s.window.isVisible(), "main window wasn't closed")
        s.check(s.outcomes == ["SHUTDOWN", "SHUTDOWN"], "requests didn't finish once each as SHUTDOWN")
        s.check(len(s.gui._data_manager._all_data_entries) == 0, "results added during shutdown")
        s.check(s.restarts == 0, "restarted on quit")
        finish()

    s.at(100, decline)
    s.at(200, accept)
    s.at(400, user_closes_indicator)
    s.at(2400, release)
    s.at(3000, done)


def quit_with_pending_insertions(s: Scenario, finish):
    """Shutdown drops results not yet inserted, returns every backlog slot and finalises once. The quit comes from
    an observer of the data manager, so it also happens in the middle of an insertion batch."""
    s.loader_module.INSERT_BATCH_SIZE = 3
    paths = [s.file(f"many{i}.txt", count=200) for i in range(3)]
    requests = []
    s.controller.request_started.connect(lambda *_: requests.append(s.controller._active))
    entries = s.gui._data_manager._all_data_entries
    s.gui._data_manager.new_data.connect(lambda _: len(entries) == 5 and quit_when_inserting())
    s.controller.submit(paths)

    def quit_when_inserting():
        s.check(bool(requests[0].pending), "nothing pending at quit")
        s.check(s.gui.quitApplication() is False, "quit didn't wait for the loader")
        s.observations["rows_at_shutdown"] = len(entries)
        s.controller.shutdown()  # a second call changes nothing
        s.check(s.controller.submit(paths) is None, "submit accepted after shutdown")
        s.at(500, done)

    def done():
        req = requests[0]
        s.observations.update(rows=len(entries), outcomes=s.outcomes, requests=len(requests))
        s.check(len(entries) == s.observations["rows_at_shutdown"], "rows added after shutdown")
        s.check(req.backlog_slots._value == s.loader_module.MAX_UNAPPLIED_FILES, "backlog slots not all released")
        s.check(s.outcomes == ["SHUTDOWN"] and len(requests) == 1, "request didn't finalise once as SHUTDOWN")
        s.check(s.closes == 1, "didn't close once")
        finish()


def restart_while_parsing(s: Scenario, finish):
    """Restart from Preferences waits for the loader, then restarts exactly once."""
    s.controller.submit([s.file("held.txt", gated=True)])

    def restart():
        s.gui.quitApplication(restart=True)
        s.at(300, release)

    def release():
        s.check(s.restarts == 0, "restarted over a running worker")
        s.importer.release()
        s.at(500, done)

    def done():
        s.observations.update(restarts=s.restarts, closes=s.closes)
        s.check(s.restarts == 1 and s.closes == 1, "didn't restart exactly once after draining")
        finish()

    s.at(100, restart)


def restart_idle(s: Scenario, finish):
    s.check(s.gui.quitApplication(restart=True) is True, "idle restart didn't quit straight away")
    s.check(s.gui.quitApplication() is True, "second quit refused")
    s.observations.update(restarts=s.restarts, closes=s.closes)
    s.check(s.restarts == 1 and s.closes == 1, "idle restart didn't run once")
    finish()


def restart_declined(s: Scenario, finish):
    s.answer = False
    s.check(s.gui.quitApplication(restart=True) is False, "declined restart quit")
    s.observations.update(restarts=s.restarts, closes=s.closes)
    s.check(s.restarts == 0 and s.closes == 0, "declined restart restarted anyway")
    finish()


def quit_idle(s: Scenario, finish):
    """Quitting while idle closes at once, and a second quit doesn't repeat the close sequence."""
    s.check(s.gui.quitApplication() is True, "idle quit refused")
    s.check(s.gui.quitApplication() is True, "second quit refused")
    s.observations.update(closes=s.closes)
    s.check(s.closes == 1, "close sequence repeated")
    finish()


def quit_now_while_parsing(s: Scenario, finish):
    """The closing dialog is modal and ignores Esc; "Quit now" runs the close sequence once and ends the
    process without waiting for a parse that never finishes."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    exits = []
    s.gui_module.os._exit = exits.append
    s.controller.submit([s.file("stuck.txt", gated=True)])

    def accept():
        s.check(s.gui.quitApplication() is False, "quit didn't wait for the loader")
        dialog = s.gui._waiting_dialog
        s.check(dialog.windowModality() == Qt.WindowModality.ApplicationModal, "closing dialog isn't modal")
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        s.check(dialog.isVisible(), "Esc hid the closing dialog")

    def quit_now():
        s.check(s.closes == 0, "closed before Quit now")
        s.gui._waiting_dialog.quit_button.click()
        s.observations.update(closes=s.closes, exits=exits, restarts=s.restarts)
        s.check(exits == [0], "process wasn't ended")
        s.check(s.closes == 1 and s.gui.saveCustomConfig.call_count == 1, "close sequence didn't run once")
        s.check(s.restarts == 0, "restarted on quit")
        finish()

    s.at(100, accept)
    s.at(500, quit_now)


def destroy_explorer_while_pending(s: Scenario, finish):
    """A request that fails after its explorer was destroyed shows no report but is still logged, and the
    application still closes cleanly."""
    from PySide6.QtWidgets import QApplication

    from sas.data_explorer_error_message import DataExplorerImportReport
    from sas.refactored_data_explorer import NewDataExplorer

    warnings = []
    handler = logging.Handler(logging.WARNING)
    handler.emit = warnings.append
    logging.getLogger("sas.data_load_controller").addHandler(handler)

    explorer = NewDataExplorer(s.gui._data_manager, s.controller, s.window)
    held = s.importer.add(s.folder / "bad.txt", errors=["unreadable"], gated=True)
    explorer.loadPaths([held])

    def destroy():
        explorer.deleteLater()
        s.at(100, s.importer.release)
        s.at(400, close_application)

    def close_application():
        reports = [w for w in QApplication.topLevelWidgets() if isinstance(w, DataExplorerImportReport)]
        s.observations.update(outcomes=s.outcomes, reports=len(reports), warnings=len(warnings))
        s.check(s.outcomes == ["FAILED"], "request didn't fail")
        s.check(not reports, "report shown without an explorer")
        s.check(len(warnings) == 1, "failure wasn't logged once")
        s.check(s.gui.quitApplication() is True, "quit refused")
        finish()

    s.at(100, destroy)


SCENARIOS = {f.__name__: f for f in (quit_while_parsing, quit_with_pending_insertions, restart_while_parsing,
                                     restart_idle, restart_declined, quit_idle, quit_now_while_parsing,
                                     destroy_explorer_while_pending)}


def main(name: str) -> int:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    exit_code = EXIT_HUNG
    with tempfile.TemporaryDirectory() as folder:
        scenario = Scenario(Path(folder))

        def finish():
            nonlocal exit_code
            exit_code = EXIT_FAILED if scenario.failures else EXIT_OK
            # exit(), not quit(): quit() first asks the windows to close, which a declined quit refuses.
            app.exit()

        QTimer.singleShot(WATCHDOG_MS, app.exit)
        QTimer.singleShot(0, lambda: SCENARIOS[name](scenario, finish))
        app.exec()
        scenario.importer.release()  # never leave a worker blocked behind a gate
        print(json.dumps(scenario.observations))
        for failure in scenario.failures:
            print(failure, file=sys.stderr)
        if exit_code == EXIT_HUNG:
            print("scenario hung", file=sys.stderr)
    return exit_code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
