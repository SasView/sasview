"""Tests for the Qt-free data manager and the references holders keep to tracked objects."""
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from functools import partial
from types import SimpleNamespace

import pytest

from sas.data_manager import NewDataManager
from sas.data_references import DataReference, OwnedReference, ReferenceField, ReferenceList
from sas.stored_item import ItemCategory, StoredItem
from sas.tracked_objects import SasDataItem, TrendItem


class Item(StoredItem):
    """A tracked object; the data manager treats it as opaque."""

    def __init__(self, name: str = ""):
        self.name = name

    @property
    def display_name(self) -> str:
        return self.name

    @property
    def category(self) -> ItemCategory:
        return ItemCategory.DATA

    def __repr__(self):
        return f"Item({self.name!r})"


class Recorder:
    """Records the signals a data manager sends, in order."""

    SIGNALS = ("data_added", "data_removed", "reference_added", "reference_removed", "data_changed")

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


def clearing(holder: object, name: str):
    """An `on_removed` that clears the field name of holder."""
    return lambda ref: setattr(holder, name, None)


class TopLevelTest:
    def testAddDataShowsItemOnce(self, manager, events):
        item = Item()
        manager.add_data(item)
        manager.add_data(item)
        assert manager.all_data == [item]
        assert events.of("data_added") == [(item,)]

    def testRemovingUnusedData(self, manager, events):
        (item,) = tracked(manager, "a")
        manager.remove_data(item)
        assert not manager.is_tracked(item)
        assert events.of("data_removed") == [(item,)]

    def testRemovingSendsSignalOnceItsReferencesAreReleased(self, manager, events):
        holder, datum = tracked(manager, "holder", "datum")
        manager.reference(holder, datum, None)
        manager.remove_data(holder)
        assert events.events[-2:] == [("reference_removed", holder, datum), ("data_removed", holder)]

    def testRemovingUntrackedDataFails(self, manager):
        with pytest.raises(AssertionError):
            manager.remove_data(Item())

    def testDataOfTypeOnlyListsTopLevel(self, manager):
        holder, datum = tracked(manager, "holder", "datum")
        owned = Item("owned")
        manager.register_owned(holder, owned, None)
        assert manager.data_of_type(Item) == [holder, datum]


class ReferenceTest:
    def testReleasingLastReferenceRemovesOwnedTarget(self, manager):
        (holder,) = tracked(manager, "holder")
        owned = Item("owned")
        ref = manager.register_owned(holder, owned, None)
        assert ref.get() is owned

        ref.release()
        assert not manager.is_tracked(owned)

    def testReleasingTwiceFails(self, manager, events):
        holder, datum = tracked(manager, "holder", "datum")
        ref = manager.reference(holder, datum, None)
        ref.release()
        with pytest.raises(AssertionError):
            ref.release()
        assert events.of("reference_removed") == [(holder, datum)]

    def testReferenceSignalsNameHolderAndTarget(self, manager, events):
        holder, datum = tracked(manager, "holder", "datum")
        manager.reference(holder, datum, None).release()
        assert events.of("reference_added") == [(holder, datum)]
        assert events.of("reference_removed") == [(holder, datum)]

    def testEachReferenceKeepsTargetAlive(self, manager):
        first, second = tracked(manager, "first", "second")
        datum = Item("datum")
        first_ref = manager.register_owned(first, datum, None)
        second_ref = manager.reference(second, datum, None)

        first_ref.release()
        assert manager.is_tracked(datum)
        second_ref.release()
        assert not manager.is_tracked(datum)

    def testBothEndsMustBeTracked(self, manager):
        (item,) = tracked(manager, "a")
        with pytest.raises(AssertionError):
            manager.reference(item, Item(), None)
        with pytest.raises(AssertionError):
            manager.reference(Item(), item, None)

    @pytest.mark.parametrize("chain_length", [1, 2, 3])
    def testCyclesAreRejected(self, manager, chain_length):
        items = tracked(manager, *map(str, range(chain_length)))
        for holder, target in zip(items, items[1:]):
            manager.reference(holder, target, None)
        with pytest.raises(AssertionError):
            manager.reference(items[-1], items[0], None)

    def testQueriesFollowReferences(self, manager):
        holder, datum, other = tracked(manager, "holder", "datum", "other")
        manager.reference(holder, datum, None)
        manager.reference(holder, other, None)
        assert manager.references_of(holder) == [datum, other]
        assert manager.dependents_of(datum) == [holder]
        assert manager.dependents_of(holder) == []
        assert manager.references_of(holder, of_type=str) == []


class RemovalTest:
    def testRemovingDataRemovesItsUsers(self, manager, events):
        holder, datum, other = tracked(manager, "holder", "datum", "other")
        manager.reference(holder, datum, None)
        manager.reference(holder, other, None)

        manager.remove_data(datum)
        assert not manager.is_tracked(holder)
        assert not manager.is_tracked(datum)
        assert manager.all_data == [other]
        assert events.of("data_removed") == [(holder,), (datum,)]

    def testRemovalReachesIndirectUsers(self, manager, events):
        outer, middle, datum = tracked(manager, "outer", "middle", "datum")
        manager.reference(outer, middle, None)
        manager.reference(middle, datum, None)

        manager.remove_data(datum)
        assert manager.all_data == []
        assert events.of("data_removed") == [(outer,), (middle,), (datum,)]

    def testRemovalWithSharedUser(self, manager):
        # top uses left and right, which both use datum.
        top, left, right, datum = tracked(manager, "top", "left", "right", "datum")
        manager.reference(top, left, None)
        manager.reference(top, right, None)
        manager.reference(left, datum, None)
        manager.reference(right, datum, None)

        users = manager.all_dependents_of(datum)
        assert set(map(id, users)) == {id(top), id(left), id(right)}
        assert users.index(top) < users.index(left) and users.index(top) < users.index(right)
        assert manager.all_dependents_of(datum, of_type=str) == []

        manager.remove_data(datum)
        assert manager.all_data == []

    def testRemovingUserKeepsDataItUses(self, manager):
        holder, datum = tracked(manager, "holder", "datum")
        manager.reference(holder, datum, None)
        manager.remove_data(holder)
        assert manager.all_data == [datum]

    def testRemovingOwnedTargetKeepsHolder(self, manager, events):
        (holder,) = tracked(manager, "holder")
        owned = Item("owned")
        manager.register_owned(holder, owned, None)

        assert manager.removal_of(owned) == [owned]
        manager.remove_data(owned)
        assert manager.references_of(holder) == []
        assert not manager.is_tracked(owned)
        assert manager.all_data == [holder]
        # Told only once its reference is gone.
        assert events.events[-1] == ("data_changed", holder)

    def testOptionalFieldKeepsHolder(self, manager):
        holder = OptionalHolder()
        manager.add_data(holder)
        first, second = tracked(manager, "first", "second")
        holder.data = manager.reference(holder, first, clearing(holder, "data"))
        holder.items.append(manager.reference(holder, second, holder.items.remove))

        manager.remove_data(first, second)
        assert manager.all_data == [holder]
        assert holder.data is None
        assert list(holder.items) == []

    def testRemovedHolderReleasesItsFields(self, manager):
        (datum,) = tracked(manager, "datum")
        holder = Holder()
        manager.add_data(holder)
        holder.data = manager.reference(holder, datum, clearing(holder, "data"))
        holder.items.append(manager.register_owned(holder, Item("owned"), holder.items.remove))

        manager.remove_data(datum)
        assert manager.all_data == []
        assert holder.data is None
        assert list(holder.items) == []

    def testOwnerMustReleaseReference(self, manager):
        holder, datum = tracked(manager, "holder", "datum")
        manager.reference(holder, datum, lambda ref: None)
        with pytest.raises(AssertionError):
            manager.remove_data(holder)

    def testSurvivingHolderShieldsItsUsers(self, manager):
        outer, holder = tracked(manager, "outer", "holder")
        manager.reference(outer, holder, None)
        owned = Item("owned")
        manager.register_owned(holder, owned, None)

        manager.remove_data(owned)
        assert manager.all_data == [outer, holder]
        assert manager.references_of(outer) == [holder]

    def testHolderIsRemovedIfItRequiresAnythingRemoved(self, manager):
        # holder can do without datum, but not without middle, which requires datum.
        datum, middle = tracked(manager, "datum", "middle")
        holder = OptionalHolder()
        manager.add_data(holder)
        holder.data = manager.reference(holder, datum, clearing(holder, "data"))
        holder.owned = manager.register_owned(holder, Item("owned"), clearing(holder, "owned"))
        manager.reference(middle, datum, None)
        manager.reference(holder, middle, None)

        assert manager.removal_of(datum) == [holder, middle, datum]
        manager.remove_data(datum)
        assert manager.all_data == []

    def testRemovingSeveralAtOnce(self, manager):
        first, second, other = tracked(manager, "first", "second", "other")
        holder = OptionalHolder()
        manager.add_data(holder)
        holder.items.extend(manager.reference(holder, datum, holder.items.remove) for datum in (first, second))

        assert manager.removal_of(first, second) == [first, second]
        manager.remove_data(first, second)
        assert manager.all_data == [other, holder]
        assert holder.items.targets == []

    def testRemovalOfChangesNothing(self, manager, events):
        holder, datum = tracked(manager, "holder", "datum")
        manager.reference(holder, datum, None)
        assert manager.removal_of(datum) == [holder, datum]
        assert manager.all_data == [holder, datum]
        assert events.of("reference_removed") == []

    def testRemovingUntrackedAmongTrackedChangesNothing(self, manager):
        (datum,) = tracked(manager, "datum")
        with pytest.raises(AssertionError):
            manager.remove_data(datum, Item())
        assert manager.all_data == [datum]


class LifetimeTest:
    def testRemovingHolderCascades(self, manager, events):
        (holder,) = tracked(manager, "holder")
        middle, leaf = Item("middle"), Item("leaf")
        manager.register_owned(holder, middle, None)
        manager.register_owned(middle, leaf, None)

        manager.remove_data(holder)
        # A holder's targets are removed before the holder itself.
        assert events.of("data_removed") == [(leaf,), (middle,), (holder,)]
        assert manager.all_data == []

    def testRegisterOwnedOwnsTargetWithoutShowingIt(self, manager, events):
        (holder,) = tracked(manager, "holder")
        owned, datum = Item("owned"), Item("datum")
        manager.add_data(datum)
        manager.register_owned(holder, owned, None)
        manager.reference(owned, datum, None)
        assert owned not in manager.all_data
        assert events.of("data_added") == [(holder,), (datum,)]

        manager.remove_data(holder)
        assert not manager.is_tracked(owned)
        assert manager.is_tracked(datum)

    def testRegisterOwnedRejectsTrackedTarget(self, manager):
        holder, datum = tracked(manager, "holder", "datum")
        with pytest.raises(AssertionError):
            manager.register_owned(holder, datum, None)

    def testTrendUsesItsData(self, manager):
        first, second, left_out = (SasDataItem(SimpleNamespace(name=name)) for name in ("first", "second", "left out"))
        for datum in (first, second, left_out):
            manager.add_data(datum)
        # Stands in for a NamedTrend, which leaves out data it can't use.
        trend = TrendItem(SimpleNamespace(name="trend", data=[first.sas_data, second.sas_data]))
        manager.register_trend(trend, [first, second, left_out])
        assert manager.references_of(trend) == [first, second]
        assert trend.data.targets == [first, second]

        manager.remove_data(first)
        assert not manager.is_tracked(trend)
        assert manager.all_data == [second, left_out]


class SignalTest:
    def testFailingReceiverDoesNotInterruptUpdate(self, manager, caplog):
        holder, datum = tracked(manager, "holder", "datum")
        manager.reference(holder, datum, None)
        removed = []

        def failing(sender, **kwargs):
            raise RuntimeError("receiver bug")

        def recording(sender, **kwargs):
            removed.append(sender)

        manager.data_removed.connect(failing)
        manager.data_removed.connect(recording)
        manager.remove_data(datum)

        assert removed == [holder, datum]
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
        ref = manager.reference(holder, datum, None)
        modifications = {
            "add_data": lambda: manager.add_data(Item()),
            "remove_data": lambda: manager.remove_data(datum),
            "reference": lambda: manager.reference(datum, holder, None),
            "register_owned": lambda: manager.register_owned(holder, Item(), None),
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
class Holder(Item):
    """A holder keeping its references the recommended way."""
    name: str = "holder"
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
        holder.data = manager.reference(holder, first, clearing(holder, "data"))
        holder.data = manager.reference(holder, second, clearing(holder, "data"))
        assert manager.references_of(holder) == [second]

        holder.data = None
        assert manager.references_of(holder) == []

    def testReassigningSameReferenceKeepsIt(self, manager, holder):
        (datum,) = tracked(manager, "datum")
        holder.data = manager.reference(holder, datum, clearing(holder, "data"))
        holder.data = holder.data
        assert holder.data.get() is datum

    def testFieldsAreIndependentPerInstance(self, manager):
        first, second = Holder(), Holder()
        (datum,) = tracked(manager, "datum")
        manager.add_data(first)
        first.data = manager.reference(first, datum, clearing(first, "data"))
        assert second.data is None


class ReferenceListTest:
    @pytest.fixture
    def filled(self, manager, holder):
        items = tracked(manager, "a", "b", "c")
        holder.items.extend(manager.reference(holder, item, holder.items.remove) for item in items)
        return items

    def testTargets(self, holder, filled):
        assert holder.items.targets == filled

    @pytest.mark.parametrize("remove", [
        lambda refs: refs.remove(refs[1]),
        lambda refs: refs.pop(1),
        lambda refs: refs.__delitem__(1),
    ])
    def testRemovingReleases(self, manager, holder, filled, remove):
        remove(holder.items)
        assert manager.references_of(holder) == [filled[0], filled[2]]

    def testReplacingReleases(self, manager, holder, filled):
        holder.items[0] = manager.reference(holder, filled[2], holder.items.remove)
        assert manager.references_of(holder) == [filled[1], filled[2], filled[2]]
        assert holder.items.targets == [filled[2], filled[1], filled[2]]

    def testClearReleasesAll(self, manager, holder, filled):
        holder.items.clear()
        assert manager.references_of(holder) == []

    def testReferenceCanBeInListOnlyOnce(self, manager, holder):
        (item,) = tracked(manager, "item")
        ref = manager.reference(holder, item, holder.items.remove)
        holder.items.append(ref)
        with pytest.raises(AssertionError):
            holder.items.append(ref)
        with pytest.raises(AssertionError):
            holder.items[0:1] = [ref, ref]
        assert list(holder.items) == [ref]


@dataclass(eq=False)
class OptionalHolder(Item):
    """A holder that can do without the data it borrows."""
    name: str = "optional holder"
    data: DataReference[Item] | None = ReferenceField(required=False)
    items: ReferenceList[Item] = field(default_factory=partial(ReferenceList, required=False))
    owned: OwnedReference[Item] | None = ReferenceField()



class OwnershipTest:
    def testBorrowedTargetsAreRequired(self, manager):
        holder, datum = tracked(manager, "holder", "datum")
        ref = manager.reference(holder, datum, None)
        assert not isinstance(ref, OwnedReference) and ref.required
        assert not manager.owns(holder, datum)

    def testOwnedTargetsAreOptional(self, manager):
        (holder,) = tracked(manager, "holder")
        owned = Item("owned")
        ref = manager.register_owned(holder, owned, None)
        assert isinstance(ref, OwnedReference) and not ref.required
        assert manager.owns(holder, owned)

    def testOwnsOnlyConcernsThatHolder(self, manager):
        first, second = tracked(manager, "first", "second")
        owned = Item("owned")
        manager.register_owned(first, owned, None)
        manager.reference(second, owned, None)
        assert manager.owns(first, owned)
        assert not manager.owns(second, owned)
        assert not manager.owns(Item(), owned)

    def testFieldsOverrideRequired(self, manager):
        holder = OptionalHolder()
        manager.add_data(holder)
        first, second, third = tracked(manager, "first", "second", "third")
        holder.data = manager.reference(holder, first, clearing(holder, "data"))
        holder.items.append(manager.reference(holder, second, holder.items.remove))
        holder.items[0:1] = [manager.reference(holder, third, holder.items.remove)]
        assert not holder.data.required
        assert not holder.items[0].required

    def testOwnedReferenceCantBeRequired(self, manager, holder):
        refs = ReferenceList(required=True)
        with pytest.raises(AssertionError):
            refs.append(manager.register_owned(holder, Item("owned"), refs.remove))

    def testListAppliesRequiredToInitialReferences(self, manager, holder):
        (datum,) = tracked(manager, "datum")
        refs = ReferenceList([manager.reference(holder, datum, lambda ref: refs.remove(ref))], required=False)
        assert not refs[0].required

    def testFieldsWithoutSettingKeepDefault(self, manager, holder):
        (datum,) = tracked(manager, "datum")
        holder.data = manager.reference(holder, datum, clearing(holder, "data"))
        holder.items.append(manager.register_owned(holder, Item("owned"), holder.items.remove))
        assert holder.data.required
        assert not holder.items[0].required


def testDataManagerDoesNotImportQt():
    code = "import sys, sas.data_manager; print(any(m.startswith('PySide6') for m in sys.modules))"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "False"
