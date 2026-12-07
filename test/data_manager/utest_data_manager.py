"""Tests for the Qt-free data manager and the references holders keep to stored objects."""
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from functools import partial
from types import SimpleNamespace

import pytest

from sas.data_items import SasDataItem, TrendItem
from sas.data_manager import NewDataManager
from sas.data_references import OwnedReference, Reference, ReferenceField, ReferenceList
from sas.stored_item import ItemCategory, StoredItem


class Item(StoredItem):
    """A stored object; the data manager treats it as opaque."""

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

    SIGNALS = ("item_added", "item_removed", "reference_added", "reference_removed", "item_changed")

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


def stored(manager: NewDataManager, *names: str) -> list[Item]:
    """New items, added to the top level."""
    items = [Item(name) for name in names]
    for item in items:
        manager.add_item(item)
    return items


def clearing(holder: object, name: str):
    """An `on_removed` that clears the field name of holder."""
    return lambda ref: setattr(holder, name, None)


class TopLevelTest:
    def testAddItemShowsItOnce(self, manager, events):
        item = Item()
        manager.add_item(item)
        manager.add_item(item)
        assert manager.all_items == [item]
        assert events.of("item_added") == [(item,)]

    def testRemovingUnusedItem(self, manager, events):
        (item,) = stored(manager, "a")
        manager.remove_items(item)
        assert not manager.is_stored(item)
        assert events.of("item_removed") == [(item,)]

    def testRemovingSendsSignalOnceItsReferencesAreReleased(self, manager, events):
        holder, item = stored(manager, "holder", "item")
        manager.reference(holder, item, None)
        manager.remove_items(holder)
        assert events.events[-2:] == [("reference_removed", holder, item), ("item_removed", holder)]

    def testRemovingUnstoredItemFails(self, manager):
        with pytest.raises(AssertionError):
            manager.remove_items(Item())

    def testItemsOfTypeOnlyListsTopLevel(self, manager):
        holder, item = stored(manager, "holder", "item")
        owned = Item("owned")
        manager.register_owned(holder, owned, None)
        assert manager.items_of_type(Item) == [holder, item]


class ReferenceTest:
    def testReleasingLastReferenceRemovesOwnedTarget(self, manager):
        (holder,) = stored(manager, "holder")
        owned = Item("owned")
        ref = manager.register_owned(holder, owned, None)
        assert ref.get() is owned

        ref.release()
        assert not manager.is_stored(owned)

    def testReleasingTwiceFails(self, manager, events):
        holder, item = stored(manager, "holder", "item")
        ref = manager.reference(holder, item, None)
        ref.release()
        with pytest.raises(AssertionError):
            ref.release()
        assert events.of("reference_removed") == [(holder, item)]

    def testReferenceSignalsNameHolderAndTarget(self, manager, events):
        holder, item = stored(manager, "holder", "item")
        manager.reference(holder, item, None).release()
        assert events.of("reference_added") == [(holder, item)]
        assert events.of("reference_removed") == [(holder, item)]

    def testEachReferenceKeepsTargetAlive(self, manager):
        first, second = stored(manager, "first", "second")
        item = Item("item")
        first_ref = manager.register_owned(first, item, None)
        second_ref = manager.reference(second, item, None)

        first_ref.release()
        assert manager.is_stored(item)
        second_ref.release()
        assert not manager.is_stored(item)

    def testBothEndsMustBeStored(self, manager):
        (item,) = stored(manager, "a")
        with pytest.raises(AssertionError):
            manager.reference(item, Item(), None)
        with pytest.raises(AssertionError):
            manager.reference(Item(), item, None)

    @pytest.mark.parametrize("chain_length", [1, 2, 3])
    def testCyclesAreRejected(self, manager, chain_length):
        items = stored(manager, *map(str, range(chain_length)))
        for holder, target in zip(items, items[1:]):
            manager.reference(holder, target, None)
        with pytest.raises(AssertionError):
            manager.reference(items[-1], items[0], None)

    def testQueriesFollowReferences(self, manager):
        holder, item, other = stored(manager, "holder", "item", "other")
        manager.reference(holder, item, None)
        manager.reference(holder, other, None)
        assert manager.references_of(holder) == [item, other]
        assert manager.dependents_of(item) == [holder]
        assert manager.dependents_of(holder) == []
        assert manager.references_of(holder, of_type=str) == []


class RemovalTest:
    def testRemovingItemRemovesItsUsers(self, manager, events):
        holder, item, other = stored(manager, "holder", "item", "other")
        manager.reference(holder, item, None)
        manager.reference(holder, other, None)

        manager.remove_items(item)
        assert not manager.is_stored(holder)
        assert not manager.is_stored(item)
        assert manager.all_items == [other]
        assert events.of("item_removed") == [(item,), (holder,)]

    def testRemovalReachesIndirectUsers(self, manager, events):
        outer, middle, item = stored(manager, "outer", "middle", "item")
        manager.reference(outer, middle, None)
        manager.reference(middle, item, None)

        manager.remove_items(item)
        assert manager.all_items == []
        assert events.of("item_removed") == [(item,), (middle,), (outer,)]

    def testRemovalWithSharedUser(self, manager):
        # top uses left and right, which both use item.
        top, left, right, item = stored(manager, "top", "left", "right", "item")
        manager.reference(top, left, None)
        manager.reference(top, right, None)
        manager.reference(left, item, None)
        manager.reference(right, item, None)

        users = manager.all_dependents_of(item)
        assert set(map(id, users)) == {id(top), id(left), id(right)}
        assert users.index(top) < users.index(left) and users.index(top) < users.index(right)
        assert manager.all_dependents_of(item, of_type=str) == []

        manager.remove_items(item)
        assert manager.all_items == []

    def testRemovingUserKeepsItemsItUses(self, manager):
        holder, item = stored(manager, "holder", "item")
        manager.reference(holder, item, None)
        manager.remove_items(holder)
        assert manager.all_items == [item]

    def testRemovingOwnedTargetKeepsHolder(self, manager, events):
        (holder,) = stored(manager, "holder")
        owned = Item("owned")
        manager.register_owned(holder, owned, None)

        assert manager.would_remove(owned) == [owned]
        manager.remove_items(owned)
        assert manager.references_of(holder) == []
        assert not manager.is_stored(owned)
        assert manager.all_items == [holder]
        # Told only once its reference is gone.
        assert events.events[-1] == ("item_changed", holder)

    def testOptionalFieldKeepsHolder(self, manager):
        holder = OptionalHolder()
        manager.add_item(holder)
        first, second = stored(manager, "first", "second")
        holder.data = manager.reference(holder, first, clearing(holder, "data"))
        holder.items.append(manager.reference(holder, second, holder.items.remove))

        manager.remove_items(first, second)
        assert manager.all_items == [holder]
        assert holder.data is None
        assert list(holder.items) == []

    def testRemovedHolderReleasesItsFields(self, manager):
        (item,) = stored(manager, "item")
        holder = Holder()
        manager.add_item(holder)
        holder.data = manager.reference(holder, item, clearing(holder, "data"))
        holder.items.append(manager.register_owned(holder, Item("owned"), holder.items.remove))

        manager.remove_items(item)
        assert manager.all_items == []
        assert holder.data is None
        assert list(holder.items) == []

    def testOwnerMustReleaseReference(self, manager):
        holder, item = stored(manager, "holder", "item")
        manager.reference(holder, item, lambda ref: None)
        with pytest.raises(AssertionError):
            manager.remove_items(holder)

    def testSurvivingHolderShieldsItsUsers(self, manager):
        outer, holder = stored(manager, "outer", "holder")
        manager.reference(outer, holder, None)
        owned = Item("owned")
        manager.register_owned(holder, owned, None)

        manager.remove_items(owned)
        assert manager.all_items == [outer, holder]
        assert manager.references_of(outer) == [holder]

    def testHolderIsRemovedIfItRequiresAnythingRemoved(self, manager, events):
        # holder can do without item, but not without middle, which requires item.
        item, middle = stored(manager, "item", "middle")
        holder = OptionalHolder()
        manager.add_item(holder)
        holder.data = manager.reference(holder, item, clearing(holder, "data"))
        holder.owned = manager.register_owned(holder, Item("owned"), clearing(holder, "owned"))
        manager.reference(middle, item, None)
        manager.reference(holder, middle, None)

        assert set(manager.would_remove(item)) == {item, middle, holder}
        manager.remove_items(item)
        assert manager.all_items == []
        assert events.of("item_changed") == []  # holder lost an optional reference, but is removed too.

    def testRemovingSeveralAtOnce(self, manager, events):
        first, second, other = stored(manager, "first", "second", "other")
        holder = OptionalHolder()
        manager.add_item(holder)
        holder.items.extend(manager.reference(holder, item, holder.items.remove) for item in (first, second))

        assert set(manager.would_remove(first, second)) == {first, second}
        manager.remove_items(first, second)
        assert manager.all_items == [other, holder]
        assert holder.items.targets == []
        assert events.of("item_changed") == [(holder,)]  # Once, though it lost two references.

    def testWouldRemoveChangesNothing(self, manager, events):
        holder, item = stored(manager, "holder", "item")
        manager.reference(holder, item, None)
        assert set(manager.would_remove(item)) == {item, holder}
        assert manager.all_items == [holder, item]
        assert events.of("reference_removed") == []

    def testRemovingUnstoredAmongStoredChangesNothing(self, manager):
        (item,) = stored(manager, "item")
        with pytest.raises(AssertionError):
            manager.remove_items(item, Item())
        assert manager.all_items == [item]


class LifetimeTest:
    def testRemovingHolderCascades(self, manager, events):
        (holder,) = stored(manager, "holder")
        middle, leaf = Item("middle"), Item("leaf")
        manager.register_owned(holder, middle, None)
        manager.register_owned(middle, leaf, None)

        manager.remove_items(holder)
        # A holder's targets are removed before the holder itself.
        assert events.of("item_removed") == [(leaf,), (middle,), (holder,)]
        assert manager.all_items == []

    def testRegisterOwnedOwnsTargetWithoutShowingIt(self, manager, events):
        (holder,) = stored(manager, "holder")
        owned, item = Item("owned"), Item("item")
        manager.add_item(item)
        manager.register_owned(holder, owned, None)
        manager.reference(owned, item, None)
        assert owned not in manager.all_items
        assert events.of("item_added") == [(holder,), (item,)]

        manager.remove_items(holder)
        assert not manager.is_stored(owned)
        assert manager.is_stored(item)

    def testRegisterOwnedRejectsStoredTarget(self, manager):
        holder, item = stored(manager, "holder", "item")
        with pytest.raises(AssertionError):
            manager.register_owned(holder, item, None)

    def testTrendUsesItsData(self, manager):
        first, second, left_out = (SasDataItem(SimpleNamespace(name=name)) for name in ("first", "second", "left out"))
        for item in (first, second, left_out):
            manager.add_item(item)
        # Stands in for a NamedTrend, which leaves out data it can't use.
        trend = TrendItem(SimpleNamespace(name="trend", data=[first.sas_data, second.sas_data]))
        manager.register_trend(trend, [first, second, left_out])
        assert manager.references_of(trend) == [first, second]
        assert trend.data.targets == [first, second]

        manager.remove_items(first)
        assert not manager.is_stored(trend)
        assert manager.all_items == [second, left_out]


class SignalTest:
    def testFailingReceiverDoesNotInterruptUpdate(self, manager, caplog):
        holder, item = stored(manager, "holder", "item")
        manager.reference(holder, item, None)
        removed = []

        def failing(sender, **kwargs):
            raise RuntimeError("receiver bug")

        def recording(sender, **kwargs):
            removed.append(sender)

        manager.item_removed.connect(failing)
        manager.item_removed.connect(recording)
        manager.remove_items(item)

        assert removed == [item, holder]
        assert manager.all_items == []
        assert "receiver bug" in caplog.text

    def testReceiverCanListenToOneObject(self, manager):
        first, second = stored(manager, "first", "second")
        changed = []

        def receiver(sender, **kwargs):
            changed.append(sender)

        manager.item_changed.connect(receiver, sender=first)
        manager.notify_changed(first)
        manager.notify_changed(second)
        assert changed == [first]

    def testManagersDoNotShareReceivers(self, manager, events):
        NewDataManager().add_item(Item())
        assert events.events == []


class ThreadTest:
    def testModifyingFromAnotherThreadFails(self, manager):
        holder, item = stored(manager, "holder", "item")
        ref = manager.reference(holder, item, None)
        modifications = {
            "add_item": lambda: manager.add_item(Item()),
            "remove_items": lambda: manager.remove_items(item),
            "reference": lambda: manager.reference(item, holder, None),
            "register_owned": lambda: manager.register_owned(holder, Item(), None),
            "release": ref.release,
            "notify_changed": lambda: manager.notify_changed(item),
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
        assert manager.all_items == [holder, item]
        assert ref.get() is item


@dataclass(eq=False)
class Holder(Item):
    """A holder keeping its references the recommended way."""
    name: str = "holder"
    data: Reference[Item] | None = ReferenceField()
    items: ReferenceList[Item] = field(default_factory=ReferenceList)


@pytest.fixture
def holder(manager):
    holder = Holder()
    manager.add_item(holder)
    return holder


class ReferenceFieldTest:
    def testDefaultsToNone(self):
        assert Holder().data is None

    def testAssigningReleasesPreviousReference(self, manager, holder):
        first, second = stored(manager, "first", "second")
        holder.data = manager.reference(holder, first, clearing(holder, "data"))
        holder.data = manager.reference(holder, second, clearing(holder, "data"))
        assert manager.references_of(holder) == [second]

        holder.data = None
        assert manager.references_of(holder) == []

    def testReassigningSameReferenceKeepsIt(self, manager, holder):
        (item,) = stored(manager, "item")
        holder.data = manager.reference(holder, item, clearing(holder, "data"))
        holder.data = holder.data
        assert holder.data.get() is item

    def testFieldsAreIndependentPerInstance(self, manager):
        first, second = Holder(), Holder()
        (item,) = stored(manager, "item")
        manager.add_item(first)
        first.data = manager.reference(first, item, clearing(first, "data"))
        assert second.data is None


class ReferenceListTest:
    @pytest.fixture
    def filled(self, manager, holder):
        items = stored(manager, "a", "b", "c")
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
        (item,) = stored(manager, "item")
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
    data: Reference[Item] | None = ReferenceField(required=False)
    items: ReferenceList[Item] = field(default_factory=partial(ReferenceList, required=False))
    owned: OwnedReference[Item] | None = ReferenceField()



class OwnershipTest:
    def testBorrowedTargetsAreRequired(self, manager):
        holder, item = stored(manager, "holder", "item")
        ref = manager.reference(holder, item, None)
        assert not isinstance(ref, OwnedReference) and ref.required
        assert not manager.owns(holder, item)

    def testOwnedTargetsAreOptional(self, manager):
        (holder,) = stored(manager, "holder")
        owned = Item("owned")
        ref = manager.register_owned(holder, owned, None)
        assert isinstance(ref, OwnedReference) and not ref.required
        assert manager.owns(holder, owned)

    def testOwnsOnlyConcernsThatHolder(self, manager):
        first, second = stored(manager, "first", "second")
        owned = Item("owned")
        manager.register_owned(first, owned, None)
        manager.reference(second, owned, None)
        assert manager.owns(first, owned)
        assert not manager.owns(second, owned)
        assert not manager.owns(Item(), owned)

    def testFieldsOverrideRequired(self, manager):
        holder = OptionalHolder()
        manager.add_item(holder)
        first, second, third = stored(manager, "first", "second", "third")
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
        (item,) = stored(manager, "item")
        refs = ReferenceList([manager.reference(holder, item, lambda ref: refs.remove(ref))], required=False)
        assert not refs[0].required

    def testFieldsWithoutSettingKeepDefault(self, manager, holder):
        (item,) = stored(manager, "item")
        holder.data = manager.reference(holder, item, clearing(holder, "data"))
        holder.items.append(manager.register_owned(holder, Item("owned"), holder.items.remove))
        assert holder.data.required
        assert not holder.items[0].required


def testDataManagerDoesNotImportQt():
    code = "import sys, sas.data_manager; print(any(m.startswith('PySide6') for m in sys.modules))"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "False"
