"""Tests for the perspective base class, which mixes Qt with deciding what data a perspective accepts."""
from abc import ABCMeta

import pytest
from PySide6.QtCore import QObject

from sas.data_items import PlotItem
from sas.data_manager import NewDataManager
from sas.refactored import Perspective, number_perspective
from sas.stored_item import ItemCategory, StoredItem


class Sample(StoredItem):
    """Stand-in for loaded data."""

    def __init__(self, name: str):
        self.name = name

    @property
    def display_name(self) -> str:
        return self.name

    @property
    def category(self) -> ItemCategory:
        return ItemCategory.DATA

    def __repr__(self):
        return f"Sample({self.name!r})"


class SamplePerspective(Perspective):
    """A perspective accepting Samples, recording the ones it receives."""

    title = "Sample Perspective"
    name = "Sample"

    def __init__(self, manager: NewDataManager, multiple: bool = True, rejection_reason: str | None = None):
        super().__init__(manager, None)
        self._multiple = multiple
        self._reason = rejection_reason
        self.received: list[Sample] = []

    @property
    def accepted_data(self):
        return [(Sample, self.received.append)]

    @property
    def supports_multiple_data(self) -> bool:
        return self._multiple

    def rejection_reason(self, datum) -> str | None:
        return self._reason

    def setData(self, data_item, is_batch=False):
        pass

    def removeData(self, data):
        pass


@pytest.fixture
def manager():
    return NewDataManager()


def load(manager: NewDataManager, *names: str) -> list[Sample]:
    samples = [Sample(name) for name in names]
    for sample in samples:
        manager.register_item(None, sample)
    return samples


def open_perspective(manager: NewDataManager, **kwargs) -> SamplePerspective:
    perspective = SamplePerspective(manager, **kwargs)
    number_perspective(perspective, manager.items_of_type(Perspective))
    manager.register_item(None, perspective)
    return perspective


def add_plot(manager: NewDataManager, sample: Sample) -> PlotItem:
    plot = PlotItem()
    manager.register_item(None, plot)
    plot.data = manager.add_reference(plot, sample)
    return plot


def testQtItemMissingInterfaceAsserts(qapp):
    """Qt classes can be instantiated while abstract, so the interface's own bodies assert instead."""
    class Incomplete(QObject, StoredItem, metaclass=type("Meta", (ABCMeta, type(QObject)), {})):
        @property
        def display_name(self) -> str:
            return "incomplete"

    with pytest.raises(AssertionError, match="category"):
        _ = Incomplete().category


class PerspectiveTest:
    def testAcceptDataHandlesEachDatumOnce(self, qapp, manager):
        first, second = load(manager, "first", "second")
        perspective = open_perspective(manager)
        perspective.accept_data([first, second, first])
        assert len(perspective.associatedData) == 2 and set(perspective.associatedData) == {first, second}
        assert len(perspective.received) == 2 and set(perspective.received) == {first, second}

    @pytest.mark.parametrize("multiple, already_sent, to_send", [
        (False, [], ["first", "second"]),   # two datasets for a single-data perspective
        (False, ["first"], ["second"]),     # a second dataset for a single-data perspective
        (True, ["first"], ["second", "first"]),  # already sent
        (True, [], ["first", "plot"]),      # a type it doesn't accept
    ])
    def testRejectedSendSendsNothing(self, qapp, manager, multiple, already_sent, to_send):
        first, second = load(manager, "first", "second")
        perspective = open_perspective(manager, multiple=multiple)
        perspective.accept_data([first] if already_sent else [])
        data = {"first": first, "second": second, "plot": add_plot(manager, first)}
        to_send = [data[name] for name in to_send]

        assert not perspective.can_accept(to_send)
        with pytest.raises(ValueError):
            perspective.accept_data(to_send)
        assert perspective.associatedData == ([first] if already_sent else [])
        assert perspective.received == perspective.associatedData

    def testNothingToSendCannotBeAccepted(self, qapp, manager):
        assert not open_perspective(manager).can_accept([])

    def testClosingRemovesIt(self, qapp, manager):
        perspective = open_perspective(manager)
        perspective.done(0)
        assert not manager.is_stored(perspective)
