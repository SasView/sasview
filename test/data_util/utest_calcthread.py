"""CalcThread's work queue and thread lifecycle."""

import threading
import time

from sas.sascalc.data_util.calcthread import CalcThread

TIMEOUT = 5


class Work(CalcThread):
    """Records each unit it computes. Units wait for ``gate``, and ``defer_start`` keeps the thread from starting."""

    def __init__(self, defer_start=False):
        super().__init__(yieldtime=0)
        self.defer_start = defer_start
        self.starts = 0
        self.done = []
        self.active = 0
        self.overlapped = False
        self.started = threading.Event()
        self.gate = threading.Event()
        self.gate.set()

    def _start_thread(self):
        self.starts += 1
        if not self.defer_start:
            super()._start_thread()

    def compute(self, n):
        self.active += 1
        self.overlapped |= self.active > 1
        self.started.set()
        self.gate.wait(TIMEOUT)
        self.active -= 1
        self.done.append(n)


def wait_idle(work: Work):
    deadline = time.monotonic() + TIMEOUT
    while work.isrunning():
        assert time.monotonic() < deadline, "work never finished"
        time.sleep(0.001)


def testLockIsFreeOnceWorkIsDone():
    work = Work()
    work.queue(1)
    wait_idle(work)

    assert work._lock.acquire(timeout=1), "the finished thread kept the lock"
    work._lock.release()
    # These all take the lock, so they used to block forever once a thread had finished
    work.ready(2.5)
    work.stop()
    work.queue(2)
    wait_idle(work)
    assert work.done == [1, 2]


def testRunningFromQueueUntilDone():
    work = Work()
    work.gate.clear()

    work.queue(1)
    assert work.isrunning()  # before the thread has even started

    work.gate.set()
    wait_idle(work)
    assert work.done == [1]


def testUnitsQueuedWhileRunningShareTheThread():
    work = Work()
    work.gate.clear()
    work.queue(1)
    assert work.started.wait(TIMEOUT)

    work.queue(2)
    work.queue(3)
    work.gate.set()
    wait_idle(work)

    assert work.done == [1, 2, 3]
    assert work.starts == 1 and not work.overlapped


def testStopBeforeTheThreadStartsSkipsTheWork():
    work = Work(defer_start=True)
    work.queue(1)
    work.stop()

    work._run()  # the thread starts late

    assert work.done == [] and not work.isrunning()
