"""Tests for the Qt-free data manager and the references holders keep to tracked objects."""
import subprocess
import sys
import threading
from dataclasses import dataclass, field

import pytest

from sas.data_manager import NewDataManager
from sas.data_references import DataReference, ReferenceField, ReferenceList


class Item:
    """A tracked object; the data manager treats it as opaque."""

    def __init__(self, name: str = ""):
        self.name = name

    def __repr__(self):
        return f"Item({self.name!r})"


class Recorder:
    """Records the signals a data manager sends, in order."""

    SIGNALS = ("data_added", "data_removed", "reference_added", "reference_removed", "data_destroyed", "data_changed")

    def __init__(self, manager: NewDataManager):
        self.events: list[tuple] = []
        for name in self.SIGNALS:
            getattr(manager, name).connect(self._receiver(name), weak=False)

    def _receiver(self, name):
        def receive(sender, **kwargs):
            self.events.append((name, sender, *kwargs.values()))
        return receive

    def of(self, name: str) -> list[tuple]:
        return [event[1:] for event in self.events if event[0] == name]


@pytest.fixture
def manager():
    return NewDataManager()


@pytest.fixture
def events(manager):
    return Recorder(manager)


def tracked(manager: NewDataManager, *names: str) -> list[Item]:
    """New items, added to the top level."""
    items = [Item(name) for name in names]
    for item in items:
        manager.add_data(item)
    return items


class TopLevelTest:
    def testAddDataShowsItemOnce(self, manager, events):
        item = Item()
        manager.add_data(item)
        manager.add_data(item)
        assert manager.all_data == [item]
        assert events.of("data_added") == [(item,)]

    def testRemovingUnusedDataDestroysIt(self, manager, events):
        (item,) = tracked(manager, "a")
        manager.remove_data(item)
        assert not manager.is_tracked(item)
        assert events.of("data_removed") == [(item,)]
        assert events.of("data_destroyed") == [(item,)]

    def testRemovingUntrackedDataFails(self, manager):
        with pytest.raises(ValueError):
            manager.remove_data(Item())

    def testDataOfTypeOnlyListsTopLevel(self, manager):
        holder, datum = tracked(manager, "holder", "datum")
        owned = Item("owned")
        manager.reference_new(holder, owned)
        assert manager.data_of_type(Item) == [holder, datum]


class ReferenceTest:
    def testReferenceKeepsRemovedDataAlive(self, manager, events):
        holder, datum = tracked(manager, "holder", "datum")
        ref = manager.reference(holder, datum)

        manager.remove_data(datum)
        assert manager.is_tracked(datum)
        assert ref.get() is datum
        assert events.of("data_destroyed") == []

        ref.release()
        assert not manager.is_tracked(datum)
        assert not ref
        with pytest.raises(ValueError):
            ref.get()

    def testReleaseIsIdempotent(self, manager, events):
        holder, datum = tracked(manager, "holder", "datum")
        ref = manager.reference(holder, datum)
        ref.release()
        ref.release()
        assert events.of("reference_removed") == [(holder, datum)]

    def testReferenceSignalsNameHolderAndTarget(self, manager, events):
        holder, datum = tracked(manager, "holder", "datum")
        manager.reference(holder, datum).release()
        assert events.of("reference_added") == [(holder, datum)]
        assert events.of("reference_removed") == [(holder, datum)]

    def testEachReferenceKeepsTargetAlive(self, manager):
        first, second, datum = tracked(manager, "first", "second", "datum")
        first_ref = manager.reference(first, datum)
        second_ref = manager.reference(second, datum)
        manager.remove_data(datum)

        first_ref.release()
        assert manager.is_tracked(datum)
        second_ref.release()
        assert not manager.is_tracked(datum)

    def testBothEndsMustBeTracked(self, manager):
        (item,) = tracked(manager, "a")
        with pytest.raises(ValueError):
            manager.reference(item, Item())
        with pytest.raises(ValueError):
            manager.reference(Item(), item)

    @pytest.mark.parametrize("chain_length", [1, 2, 3])
    def testCyclesAreRejected(self, manager, chain_length):
        items = tracked(manager, *map(str, range(chain_length)))
        for holder, target in zip(items, items[1:]):
            manager.reference(holder, target)
        with pytest.raises(ValueError):
            manager.reference(items[-1], items[0])

    def testQueriesFollowReferences(self, manager):
        holder, datum, other = tracked(manager, "holder", "datum", "other")
        manager.reference(holder, datum)
        manager.reference(holder, other)
        assert manager.references_of(holder) == [datum, other]
        assert manager.dependents_of(datum) == [holder]
        assert manager.dependents_of(holder) == []
        assert manager.references_of(holder, of_type=str) == []


class LifetimeTest:
    def testDestroyingHolderCascades(self, manager, events):
        holder, middle, leaf = tracked(manager, "holder", "middle", "leaf")
        manager.reference(holder, middle)
        manager.reference(middle, leaf)
        manager.remove_data(middle)
        manager.remove_data(leaf)

        manager.remove_data(holder)
        # A holder's targets are destroyed before the holder itself.
        assert events.of("data_destroyed") == [(leaf,), (middle,), (holder,)]
        assert manager.all_data == []

    def testCascadeStopsAtDataStillInUse(self, manager):
        holder, datum = tracked(manager, "holder", "datum")
        manager.reference(holder, datum)
        manager.remove_data(holder)
        assert manager.is_tracked(datum)
        assert manager.all_data == [datum]

    def testReferenceNewOwnsTargetWithoutShowingIt(self, manager, events):
        (holder,) = tracked(manager, "holder")
        owned, datum = Item("owned"), Item("datum")
        manager.add_data(datum)
        manager.reference_new(holder, owned)
        manager.reference(owned, datum)
        assert owned not in manager.all_data
        assert events.of("data_added") == [(holder,), (datum,)]

        manager.remove_data(holder)
        assert not manager.is_tracked(owned)
        assert manager.is_tracked(datum)

    def testReferenceNewRejectsTrackedTarget(self, manager):
        holder, datum = tracked(manager, "holder", "datum")
        with pytest.raises(ValueError):
            manager.reference_new(holder, datum)

    def testTrendKeepsItsDataAlive(self, manager):
        first, second = tracked(manager, "first", "second")
        trend = Item("trend")
        trend.data = [first, second]
        manager.register_trend(trend)
        manager.remove_data(first)
        manager.remove_data(second)
        assert manager.references_of(trend) == [first, second]

        manager.remove_data(trend)
        assert not manager.is_tracked(first)
        assert not manager.is_tracked(second)


class SignalTest:
    def testFailingReceiverDoesNotInterruptUpdate(self, manager, caplog):
        holder, datum = tracked(manager, "holder", "datum")
        manager.reference(holder, datum)
        manager.remove_data(datum)
        destroyed = []

        def failing(sender, **kwargs):
            raise RuntimeError("receiver bug")

        def recording(sender, **kwargs):
            destroyed.append(sender)

        manager.data_destroyed.connect(failing)
        manager.data_destroyed.connect(recording)
        manager.remove_data(holder)

        assert destroyed == [datum, holder]
        assert manager.all_data == []
        assert "receiver bug" in caplog.text

    def testReceiverCanListenToOneObject(self, manager):
        first, second = tracked(manager, "first", "second")
        changed = []

        def receiver(sender, **kwargs):
            changed.append(sender)

        manager.data_changed.connect(receiver, sender=first)
        manager.notify_changed(first)
        manager.notify_changed(second)
        assert changed == [first]

    def testManagersDoNotShareReceivers(self, manager, events):
        NewDataManager().add_data(Item())
        assert events.events == []


class ThreadTest:
    def testModifyingFromAnotherThreadFails(self, manager):
        holder, datum = tracked(manager, "holder", "datum")
        ref = manager.reference(holder, datum)
        modifications = {
            "add_data": lambda: manager.add_data(Item()),
            "remove_data": lambda: manager.remove_data(datum),
            "reference": lambda: manager.reference(datum, holder),
            "reference_new": lambda: manager.reference_new(holder, Item()),
            "release": ref.release,
            "notify_changed": lambda: manager.notify_changed(datum),
        }
        refused = []

        def worker():
            for name, modify in modifications.items():
                try:
                    modify()
                except AssertionError:
                    refused.append(name)

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join()

        assert refused == list(modifications)
        assert manager.all_data == [holder, datum]
        assert ref.get() is datum


@dataclass(eq=False)
class Holder:
    """A holder keeping its references the recommended way."""
    data: DataReference[Item] | None = ReferenceField()
    items: ReferenceList[Item] = field(default_factory=ReferenceList)


@pytest.fixture
def holder(manager):
    holder = Holder()
    manager.add_data(holder)
    return holder


class ReferenceFieldTest:
    def testDefaultsToNone(self):
        assert Holder().data is None

    def testAssigningReleasesPreviousReference(self, manager, holder):
        first, second = tracked(manager, "first", "second")
        holder.data = manager.reference(holder, first)
        holder.data = manager.reference(holder, second)
        assert manager.references_of(holder) == [second]

        holder.data = None
        assert manager.references_of(holder) == []

    def testReassigningSameReferenceKeepsIt(self, manager, holder):
        (datum,) = tracked(manager, "datum")
        holder.data = manager.reference(holder, datum)
        holder.data = holder.data
        assert holder.data.get() is datum

    def testFieldsAreIndependentPerInstance(self, manager):
        first, second = Holder(), Holder()
        (datum,) = tracked(manager, "datum")
        manager.add_data(first)
        first.data = manager.reference(first, datum)
        assert second.data is None


class ReferenceListTest:
    @pytest.fixture
    def filled(self, manager, holder):
        items = tracked(manager, "a", "b", "c")
        holder.items.extend(manager.reference(holder, item) for item in items)
        return items

    def testTargets(self, holder, filled):
        assert holder.items.targets == filled

    @pytest.mark.parametrize("remove", [
        lambda refs: refs.remove(refs[1]),
        lambda refs: refs.pop(1),
        lambda refs: refs.__delitem__(1),
    ])
    def testRemovingReleases(self, manager, holder, filled, remove):
        removed = holder.items[1]
        remove(holder.items)
        assert removed.released
        assert manager.references_of(holder) == [filled[0], filled[2]]

    def testReplacingReleases(self, manager, holder, filled):
        replaced = holder.items[0]
        holder.items[0] = manager.reference(holder, filled[2])
        assert replaced.released
        assert holder.items.targets == [filled[2], filled[1], filled[2]]

    def testClearReleasesAll(self, manager, holder, filled):
        holder.items.clear()
        assert manager.references_of(holder) == []

    def testReferenceAtTwoIndicesSurvivesRemovingOne(self, manager, holder):
        (item,) = tracked(manager, "item")
        ref = manager.reference(holder, item)
        holder.items.extend([ref, ref])
        del holder.items[0]
        assert not ref.released


def testDataManagerDoesNotImportQt():
    code = "import sys, sas.data_manager; print(any(m.startswith('PySide6') for m in sys.modules))"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "False"
