"""FitThread runs fits on its own thread pool, and every running fit can be stopped at once."""

import threading
import time
from unittest import mock

from sas.qtgui.Perspectives.Fitting.FitThread import FitThread, fits_idle, stop_all_fits

WAIT_MS = 5000


class FakeFitter:
    """Stands in for a sascalc Fit. fit() checks for interruption until released, as bumps' abort_test does."""

    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.thread = None

    def fit(self, msg_q, q, handler, curr_thread, reset_flag):
        self.thread = threading.current_thread()
        self.started.set()
        while not self.release.is_set():
            curr_thread.isquit()
            time.sleep(0.001)
        return "result"


def start_fit(fitter: FakeFitter, completefn) -> tuple[FitThread, mock.MagicMock]:
    """Start a fit the way FittingWidget does. Returns the fit and its progress handler."""
    handler = mock.MagicMock()
    fit = FitThread(fn=[fitter], page_id=[[1]], handler=handler, batch_outputs={}, completefn=completefn)
    fit.queue()
    fit.ready(2.5)
    return fit, handler


class FitThreadTest:

    def testFitRunsOnThePoolAndReportsItsResult(self, qtbot):
        fitter, results = FakeFitter(), []
        fit, handler = start_fit(fitter, results.append)
        assert fit.isrunning() and not fits_idle()

        fitter.release.set()
        qtbot.waitUntil(fits_idle, timeout=WAIT_MS)

        assert fitter.thread is not threading.main_thread()
        assert not fit.isrunning()
        ((fit_results, elapsed),) = results
        assert fit_results == ["result"]
        handler.stop.assert_not_called()

    def testStopAllFitsStopsEveryFit(self, qtbot):
        first, second = FakeFitter(), FakeFitter()
        completefn = mock.MagicMock()
        first_fit, first_handler = start_fit(first, completefn)
        second_fit, _ = start_fit(second, completefn)
        assert first.started.wait(WAIT_MS / 1000)

        stop_all_fits()
        qtbot.waitUntil(fits_idle, timeout=WAIT_MS)

        # The second fit may not have had a thread yet; either way neither fit completes
        first_handler.stop.assert_called_once()
        completefn.assert_not_called()
        assert not first_fit.isrunning() and not second_fit.isrunning()
