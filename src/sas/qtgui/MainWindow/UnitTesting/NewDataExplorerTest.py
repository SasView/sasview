"""Tests for the refactored data explorer and the perspective base class, as driven by the data manager."""
from abc import ABCMeta

import pytest
from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QTreeWidgetItem, QTreeWidgetItemIterator

from sas.data_explorer_filter_button import FILTER_TYPES
from sas.data_items import FitItem, FitModelParameters, PlotItem
from sas.data_manager import NewDataManager
from sas.refactored import Perspective, number_perspective
from sas.refactored_data_explorer import NewDataExplorer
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
        self._rejection_reason = rejection_reason
        self.received: list[Sample] = []

    @property
    def accepted_data(self):
        return [(Sample, self.received.append)]

    @property
    def supports_multiple_data(self) -> bool:
        return self._multiple

    def rejection_reason(self, datum) -> str | None:
        return self._rejection_reason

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


def add_plot(manager: NewDataManager, perspective: Perspective, sample: Sample) -> PlotItem:
    plot = PlotItem()
    perspective.addPlot(plot)
    plot.data = manager.get_reference(plot, sample)
    return plot


def add_fit_plot(manager: NewDataManager, perspective: Perspective,
                 sample: Sample) -> tuple[PlotItem, FitItem, Sample]:
    """A plot of sample with a fit to it, the way the Inversion perspective makes them."""
    plot = add_plot(manager, perspective, sample)
    fit = FitItem(FitModelParameters())
    plot.fit = manager.register_item(plot, fit)
    curve = Sample("curve")
    fit.curve = manager.register_item(fit, curve)
    fit.data = manager.get_reference(fit, sample)
    manager.notify_changed(fit)
    return plot, fit, curve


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
        perspective.acceptData([first, second, first])
        assert perspective.associatedData == [first, second]
        assert perspective.received == [first, second]

    @pytest.mark.parametrize("multiple, already_sent, to_send", [
        (False, [], ["first", "second"]),   # two datasets for a single-data perspective
        (False, ["first"], ["second"]),     # a second dataset for a single-data perspective
        (True, ["first"], ["second", "first"]),  # already sent
        (True, [], ["first", "plot"]),      # a type it doesn't accept
    ])
    def testRejectedSendSendsNothing(self, qapp, manager, multiple, already_sent, to_send):
        first, second = load(manager, "first", "second")
        perspective = open_perspective(manager, multiple=multiple)
        perspective.acceptData([first] if already_sent else [])
        data = {"first": first, "second": second, "plot": add_plot(manager, open_perspective(manager), first)}
        to_send = [data[name] for name in to_send]

        assert not perspective.canAccept(to_send)
        with pytest.raises(ValueError):
            perspective.acceptData(to_send)
        assert perspective.associatedData == ([first] if already_sent else [])
        assert perspective.received == perspective.associatedData

    def testNothingToSendCannotBeAccepted(self, qapp, manager):
        assert not open_perspective(manager).canAccept([])

    def testRejectionReasonOnlyCheckedOnSend(self, qapp, manager):
        (sample,) = load(manager, "sample")
        perspective = open_perspective(manager, rejection_reason="missing axes")
        # Send stays enabled, so the user can be told why it fails.
        assert perspective.canAccept(sample)
        with pytest.raises(ValueError, match="missing axes"):
            perspective.acceptData(sample)
        assert perspective.associatedData == []

    def testClosingRemovesItsPlotsButKeepsData(self, qapp, manager):
        (sample,) = load(manager, "sample")
        perspective = open_perspective(manager)
        perspective.acceptData(sample)
        plot = add_plot(manager, perspective, sample)

        perspective.done(0)
        assert not manager.is_stored(perspective)
        assert not manager.is_stored(plot)
        assert manager.all_items == [sample]

    def testRemovingItsDataClosesIt(self, qapp, manager):
        (sample,) = load(manager, "sample")
        perspective = open_perspective(manager)
        perspective.acceptData(sample)
        plot = add_plot(manager, perspective, sample)

        manager.remove_items(sample)
        assert not manager.is_stored(perspective)
        assert not manager.is_stored(plot)
        assert manager.all_items == []

    def testRemovingItsPlotKeepsIt(self, qapp, manager):
        (sample,) = load(manager, "sample")
        perspective = open_perspective(manager)
        perspective.acceptData(sample)
        plot = add_plot(manager, perspective, sample)

        assert manager.would_remove(plot) == [plot]
        manager.remove_items(plot)
        assert not manager.is_stored(plot)
        assert perspective.associatedPlots == []
        assert perspective.associatedData == [sample]
        assert manager.all_items == [sample, perspective]

    def testRemovingModifierKeepsPlot(self, qapp, manager):
        (sample,) = load(manager, "sample")
        perspective = open_perspective(manager)
        plot = add_plot(manager, perspective, sample)
        modifier = Sample("modifier")
        plot.modifiers.append(manager.register_item(plot, modifier))
        assert manager.owns(plot, modifier) and modifier not in manager.all_items

        manager.remove_items(modifier)
        assert list(plot.modifiers) == []  # Drawing the plot goes through every modifier.
        assert perspective.associatedPlots == [plot]

    def testRemovingFitCurveKeepsFit(self, qapp, manager):
        (sample,) = load(manager, "sample")
        perspective = open_perspective(manager)
        plot, fit, curve = add_fit_plot(manager, perspective, sample)

        assert manager.would_remove(curve) == [curve]
        manager.remove_items(curve)
        assert fit.curve is None
        assert plot.fit.get() is fit
        assert perspective.associatedPlots == [plot]

    def testRemovingFittedDataRemovesFitAndPlot(self, qapp, manager):
        (sample,) = load(manager, "sample")
        perspective = open_perspective(manager)
        plot, fit, curve = add_fit_plot(manager, perspective, sample)

        manager.remove_items(sample)
        assert not any(manager.is_stored(obj) for obj in (plot, fit, curve))
        # It was never sent the data, it only showed the plot.
        assert manager.all_items == [perspective]
        assert perspective.associatedPlots == []

    def testClearPlotsRemovesThem(self, qapp, manager):
        (sample,) = load(manager, "sample")
        perspective = open_perspective(manager)
        plot = add_plot(manager, perspective, sample)
        perspective.clearPlots()
        assert perspective.associatedPlots == []
        assert not manager.is_stored(plot)
        assert manager.is_stored(sample)


@pytest.fixture
def explorer(qtbot, manager):
    explorer = NewDataExplorer(manager, None)
    qtbot.addWidget(explorer)
    return explorer


def items_showing(explorer: NewDataExplorer, datum) -> list[QTreeWidgetItem]:
    items = []
    iterator = QTreeWidgetItemIterator(explorer.tree_view)
    while (item := iterator.value()) is not None:
        if item.data(0, Qt.ItemDataRole.UserRole) is datum:
            items.append(item)
        iterator += 1
    return items


def children_of(item: QTreeWidgetItem) -> list:
    return [item.child(i).data(0, Qt.ItemDataRole.UserRole) for i in range(item.childCount())]


def select(explorer: NewDataExplorer, *data):
    tree = explorer.tree_view
    tree.clearSelection()
    for datum in data:
        top_level = [item for item in items_showing(explorer, datum) if item.parent() is None]
        top_level[0].setSelected(True)


class ExplorerTreeTest:
    def testNewDataGoesAboveLoadRow(self, explorer, manager):
        first, second = load(manager, "first", "second")
        tree = explorer.tree_view
        shown = [tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole) for i in range(tree.topLevelItemCount())]
        assert shown == [first, second, None]
        assert tree.dataItemCount() == 2

    def testReferencesShownUnderEveryOccurrenceOfHolder(self, explorer, manager):
        outer, holder, sample = load(manager, "outer", "holder", "sample")
        manager.get_reference(outer, holder)
        ref = manager.get_reference(holder, sample)
        holder_items = items_showing(explorer, holder)
        assert len(holder_items) == 2
        assert all(children_of(item) == [sample] for item in holder_items)

        ref.release()
        assert all(children_of(item) == [] for item in holder_items)

    def testNewItemShowsWhatItAlreadyReferences(self, explorer, manager):
        outer, sample = load(manager, "outer", "sample")
        owned = Sample("owned")
        manager.register_item(sample, owned)
        manager.get_reference(outer, sample)
        (nested,) = [item for item in items_showing(explorer, sample) if item.parent() is not None]
        assert children_of(nested) == [owned]

    def testOnlyBorrowedChildrenAreMarked(self, explorer, manager):
        holder, sample = load(manager, "holder", "sample")
        manager.get_reference(holder, sample)
        owned = Sample("owned")
        manager.register_item(holder, owned)
        # Including when the holder's item is made after the references.
        outer = Sample("outer")
        manager.register_item(None, outer)
        manager.get_reference(outer, holder)

        for holder_item in items_showing(explorer, holder):
            borrowed, part = holder_item.child(0), holder_item.child(1)
            assert borrowed.font(0).italic() and borrowed.toolTip(0)
            assert not part.font(0).italic() and not part.toolTip(0)
        (top_level,) = [item for item in items_showing(explorer, sample) if item.parent() is None]
        assert not top_level.font(0).italic()

    def testFitShowsCurveAsPartAndDataAsBorrowed(self, explorer, manager):
        (sample,) = load(manager, "sample")
        perspective = open_perspective(manager)
        _, fit, curve = add_fit_plot(manager, perspective, sample)

        (fit_item,) = items_showing(explorer, fit)
        assert fit_item.text(0) == "Fit of sample"
        assert children_of(fit_item) == [curve, sample]
        assert not fit_item.child(0).font(0).italic()
        assert fit_item.child(1).font(0).italic()

    def testHandedOverItemIsShownOnlyUnderItsMaker(self, explorer, manager):
        maker, user = load(manager, "maker", "user")
        output = Sample("output")
        manager.register_item(maker, output, transfer_ownership=True)
        manager.get_reference(user, output)

        (top_level,) = [item for item in items_showing(explorer, output) if item.parent() is None]
        assert top_level.isHidden()
        (under_maker,) = [item for item in items_showing(explorer, output) if item.parent() is not None
                          and item.parent().data(0, Qt.ItemDataRole.UserRole) is maker]
        assert not under_maker.isHidden() and not under_maker.font(0).italic()
        (under_user,) = [item for item in items_showing(explorer, output) if item.parent() is not None
                         and item.parent().data(0, Qt.ItemDataRole.UserRole) is user]
        assert under_user.font(0).italic()

    def testHandedOverItemMovesToTopLevelWhenMakerIsRemoved(self, explorer, manager):
        (maker,) = load(manager, "maker")
        output = Sample("output")
        manager.register_item(maker, output, transfer_ownership=True)
        explorer.tree_view.setShownTypes({ItemCategory.PERSPECTIVE})

        manager.remove_items(maker)
        (top_level,) = items_showing(explorer, output)
        assert top_level.isHidden()  # Still filtered out.
        explorer.tree_view.setShownTypes(set(ItemCategory))
        assert not top_level.isHidden()

    def testNameFollowsReferencesOnceFilledIn(self, explorer, manager):
        (sample,) = load(manager, "sample")
        plot = PlotItem()
        manager.register_item(None, plot)
        plot.data = manager.get_reference(plot, sample)
        manager.notify_changed(plot)
        (item,) = items_showing(explorer, plot)
        assert item.text(0) == "Plot of sample"

    def testFilterHidesNewChildrenOfHiddenTypes(self, explorer, manager):
        (sample,) = load(manager, "sample")
        perspective = open_perspective(manager)
        explorer.tree_view.setShownTypes({ItemCategory.PERSPECTIVE})
        perspective.acceptData(sample)
        assert all(item.isHidden() for item in items_showing(explorer, sample))

        explorer.tree_view.setShownTypes(set(ItemCategory))
        assert not any(item.isHidden() for item in items_showing(explorer, sample))

    def testFilterOffersEveryCategory(self):
        assert set(FILTER_TYPES) == set(ItemCategory)


class ExplorerRemoveTest:
    @pytest.fixture
    def confirmations(self, explorer, monkeypatch):
        """The lists of affected items the user is asked about. Answers yes
        unless `confirmations.answer` is set to False."""
        class Confirmations(list):
            answer = True

        asked = Confirmations()

        def confirm(affected):
            asked.append(affected)
            return asked.answer

        monkeypatch.setattr(explorer, "confirmRemoval", confirm)
        return asked

    def testRemovingUnusedDataDoesNotAsk(self, explorer, manager, confirmations):
        first, second = load(manager, "first", "second")
        select(explorer, first)
        explorer.onRemove()
        assert confirmations == []
        assert manager.all_items == [second]
        assert items_showing(explorer, first) == []

    def testRemovingUsedDataAsksAboutItsUsers(self, explorer, manager, confirmations):
        (sample,) = load(manager, "sample")
        perspective = open_perspective(manager)
        perspective.acceptData(sample)
        plot = PlotItem()
        manager.register_item(None, plot)
        plot.data = manager.get_reference(plot, sample)

        select(explorer, sample)
        explorer.onRemove()
        (affected,) = confirmations
        assert set(map(id, affected)) == {id(perspective), id(plot)}
        assert manager.all_items == []
        assert explorer.tree_view.dataItemCount() == 0
        assert explorer.targetPerspective is None

    def testDecliningRemovesNothing(self, explorer, manager, confirmations):
        (sample,) = load(manager, "sample")
        perspective = open_perspective(manager)
        perspective.acceptData(sample)
        confirmations.answer = False

        select(explorer, sample)
        explorer.onRemove()
        assert manager.all_items == [sample, perspective]
        assert perspective.associatedData == [sample]

    def testSelectedUsersAreNotListedAsAffected(self, explorer, manager, confirmations):
        first, second = load(manager, "first", "second")
        perspective = open_perspective(manager)
        perspective.acceptData([first, second])

        select(explorer, first, perspective)
        explorer.onRemove()
        assert confirmations == []
        assert manager.all_items == [second]


class ExplorerSendTest:
    def testSendGoesToMostRecentPerspective(self, explorer, manager):
        (sample,) = load(manager, "sample")
        older = open_perspective(manager)
        newer = open_perspective(manager)
        select(explorer, sample)
        assert explorer.targetPerspective is newer
        explorer.onSend()
        assert newer.associatedData == [sample]
        assert older.associatedData == []

    def testSelectingPerspectiveMakesItTarget(self, explorer, manager):
        older = open_perspective(manager)
        open_perspective(manager)
        select(explorer, older)
        assert explorer.targetPerspective is older

    def testClosingTargetFallsBackToPreviousPerspective(self, explorer, manager):
        older = open_perspective(manager)
        newer = open_perspective(manager)
        newer.done(0)
        assert explorer.targetPerspective is older
        older.done(0)
        assert explorer.targetPerspective is None
        assert not explorer.send_button.isEnabled()

    def testSendEnabledOnlyWhenTargetAcceptsSelection(self, explorer, manager):
        first, second = load(manager, "first", "second")
        open_perspective(manager, multiple=False)
        select(explorer, first, second)
        assert not explorer.send_button.isEnabled()
        select(explorer, first)
        assert explorer.send_button.isEnabled()

        explorer.onSend()
        select(explorer, second)
        assert not explorer.send_button.isEnabled()

    def testUnacceptedDataIsDimmed(self, explorer, manager):
        first, second = load(manager, "first", "second")
        perspective = open_perspective(manager, multiple=False)
        perspective.acceptData(first)

        def dimmed(datum) -> bool:
            (item,) = [item for item in items_showing(explorer, datum) if item.parent() is None]
            return item.data(0, Qt.ItemDataRole.ForegroundRole) is not None

        assert dimmed(first) and dimmed(second)
        perspective.done(0)
        assert not dimmed(first) and not dimmed(second)
