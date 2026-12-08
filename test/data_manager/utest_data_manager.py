"""Tests for the Qt-free data manager and the references holders keep to stored objects."""
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from functools import partial

import pytest

from sas.data_manager import NewDataManager
from sas.data_references import IndependentReference, OwnedReference, Reference, ReferenceField, ReferenceList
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
        manager.register_item(None, item)
    return items


class TopLevelTest:
    def testRegisteringWithoutHolderStoresTopLevelItem(self, manager, events):
        item = Item()
        ref = manager.register_item(None, item)
        assert ref.get() is item and isinstance(ref, OwnedReference) and not ref.required
        assert manager.all_items == [item]
        assert manager.dependents_of(item) == [] and manager.all_dependents_of(item) == []
        assert events.events == [("item_added", item)]

    def testRegisteringStoredItemWithoutHolderFails(self, manager):
        (item,) = stored(manager, "item")
        with pytest.raises(AssertionError):
            manager.register_item(None, item)

    def testTransferringWithoutHolderFails(self, manager):
        with pytest.raises(AssertionError):
            manager.register_item(None, Item(), transfer_ownership=True)

    def testReleasingTopLevelReferenceRemovesItem(self, manager, events):
        holder = Holder()
        manager.register_item(None, holder)
        item = Item("item")
        ref = manager.register_item(None, item)
        holder.data = manager.add_reference(holder, item)
        ref.release()
        assert not manager.is_stored(item)
        assert not manager.is_stored(holder)  # It required the item, so the removal cascades as for remove_items.
        assert manager.all_items == []
        assert ("item_removed", item) in events.events

    def testReleasingTopLevelReferenceKeepsOptionalHolder(self, manager, events):
        holder = OptionalHolder()
        manager.register_item(None, holder)
        item = Item("item")
        ref = manager.register_item(None, item)
        holder.data = manager.add_reference(holder, item)
        ref.release()
        assert not manager.is_stored(item)
        assert manager.is_stored(holder) and holder.data is None
        assert events.of("item_changed") == [(holder,)]

    def testRemovingUnusedItem(self, manager, events):
        (item,) = stored(manager, "a")
        manager.remove_items(item)
        assert not manager.is_stored(item)
        assert events.of("item_removed") == [(item,)]

    def testRemovingSendsSignalOnceItsReferencesAreReleased(self, manager, events):
        holder, item = stored(manager, "holder", "item")
        manager.add_reference(holder, item)
        manager.remove_items(holder)
        assert events.events[-2:] == [("reference_removed", holder, item, Reference), ("item_removed", holder)]

    def testRemovingUnstoredItemFails(self, manager):
        with pytest.raises(AssertionError):
            manager.remove_items(Item())

    def testItemsOfTypeOnlyListsTopLevel(self, manager):
        holder, item = stored(manager, "holder", "item")
        owned = Item("owned")
        manager.register_item(holder, owned)
        assert manager.items_of_type(Item) == [holder, item]


class ReferenceTest:
    def testReleasingLastReferenceRemovesOwnedTarget(self, manager):
        (holder,) = stored(manager, "holder")
        owned = Item("owned")
        ref = manager.register_item(holder, owned)
        assert ref.get() is owned

        ref.release()
        assert not manager.is_stored(owned)

    def testReleasingTwiceFails(self, manager, events):
        holder, item = stored(manager, "holder", "item")
        ref = manager.add_reference(holder, item)
        ref.release()
        with pytest.raises(AssertionError):
            ref.release()
        assert events.of("reference_removed") == [(holder, item, Reference)]

    def testReferenceSignalsNameHolderTargetAndKind(self, manager, events):
        holder, item = stored(manager, "holder", "item")
        manager.add_reference(holder, item).release()
        assert events.of("reference_added") == [(holder, item, Reference)]
        assert events.of("reference_removed") == [(holder, item, Reference)]

    def testReleasingOwnersReferenceRemovesBorrowedPart(self, manager):
        owner = Item("owner")
        manager.register_item(None, owner)
        borrower = OptionalHolder()
        manager.register_item(None, borrower)
        part = Item("part")
        owner_ref = manager.register_item(owner, part)
        borrower.data = manager.add_reference(borrower, part)

        owner_ref.release()
        assert not manager.is_stored(part)
        assert borrower.data is None
        assert manager.all_items == [owner, borrower]

    def testReleasingBorrowedReferenceKeepsPart(self, manager):
        owner, borrower = stored(manager, "owner", "borrower")
        part = Item("part")
        manager.register_item(owner, part)
        manager.add_reference(borrower, part).release()
        assert manager.is_stored(part)

    def testBothEndsMustBeStored(self, manager):
        (item,) = stored(manager, "a")
        with pytest.raises(AssertionError):
            manager.add_reference(item, Item())
        with pytest.raises(AssertionError):
            manager.add_reference(Item(), item)

    @pytest.mark.parametrize("chain_length", [1, 2, 3])
    def testCyclesAreRejected(self, manager, chain_length):
        items = stored(manager, *map(str, range(chain_length)))
        for holder, target in zip(items, items[1:]):
            manager.add_reference(holder, target)
        with pytest.raises(AssertionError):
            manager.add_reference(items[-1], items[0])

    def testQueriesFollowReferences(self, manager):
        holder, item, other = stored(manager, "holder", "item", "other")
        manager.add_reference(holder, item)
        manager.add_reference(holder, other)
        assert manager.references_of(holder) == [item, other]
        assert manager.dependents_of(item) == [holder]
        assert manager.dependents_of(holder) == []
        assert manager.references_of(holder, of_type=str) == []


class RemovalTest:
    def testRemovingItemRemovesItsUsers(self, manager, events):
        holder, item, other = stored(manager, "holder", "item", "other")
        manager.add_reference(holder, item)
        manager.add_reference(holder, other)

        manager.remove_items(item)
        assert not manager.is_stored(holder)
        assert not manager.is_stored(item)
        assert manager.all_items == [other]
        assert events.of("item_removed") == [(item,), (holder,)]

    def testRemovalReachesIndirectUsers(self, manager, events):
        outer, middle, item = stored(manager, "outer", "middle", "item")
        manager.add_reference(outer, middle)
        manager.add_reference(middle, item)

        manager.remove_items(item)
        assert manager.all_items == []
        assert events.of("item_removed") == [(item,), (middle,), (outer,)]

    def testRemovalWithSharedUser(self, manager):
        # top uses left and right, which both use item.
        top, left, right, item = stored(manager, "top", "left", "right", "item")
        manager.add_reference(top, left)
        manager.add_reference(top, right)
        manager.add_reference(left, item)
        manager.add_reference(right, item)

        users = manager.all_dependents_of(item)
        assert set(map(id, users)) == {id(top), id(left), id(right)}
        assert users.index(top) < users.index(left) and users.index(top) < users.index(right)
        assert manager.all_dependents_of(item, of_type=str) == []

        manager.remove_items(item)
        assert manager.all_items == []

    def testRemovingUserKeepsItemsItUses(self, manager):
        holder, item = stored(manager, "holder", "item")
        manager.add_reference(holder, item)
        manager.remove_items(holder)
        assert manager.all_items == [item]

    def testRemovingOwnedTargetKeepsHolder(self, manager, events):
        (holder,) = stored(manager, "holder")
        owned = Item("owned")
        manager.register_item(holder, owned)

        assert manager.would_remove(owned) == [owned]
        manager.remove_items(owned)
        assert manager.references_of(holder) == []
        assert not manager.is_stored(owned)
        assert manager.all_items == [holder]
        # Told only once its reference is gone.
        assert events.events[-1] == ("item_changed", holder)

    def testOwnerKeepsGoingWhenItsPartLosesWhatItRequires(self, manager, events):
        (item,) = stored(manager, "item")
        holder = Holder()
        manager.register_item(None, holder)
        part = Item("part")
        holder.items.append(manager.register_item(holder, part))
        manager.add_reference(part, item)

        assert set(manager.would_remove(item)) == {item, part}
        manager.remove_items(item)
        assert manager.all_items == [holder]
        assert list(holder.items) == []
        assert events.of("item_changed") == [(holder,)]

    def testRemovingOwnerRemovesBorrowedPart(self, manager, events):
        owner = Item("owner")
        manager.register_item(None, owner)
        borrower = OptionalHolder()
        manager.register_item(None, borrower)
        part = Item("part")
        manager.register_item(owner, part)
        borrower.data = manager.add_reference(borrower, part)

        assert set(manager.would_remove(owner)) == {owner, part}
        manager.remove_items(owner)
        assert not manager.is_stored(part)
        assert borrower.data is None
        assert manager.all_items == [borrower]
        assert events.of("item_changed") == [(borrower,)]

    def testRemovingOwnerRemovesWhatRequiresItsPart(self, manager):
        owner, user = stored(manager, "owner", "user")
        part = Item("part")
        manager.register_item(owner, part)
        manager.add_reference(user, part)

        assert set(manager.would_remove(owner)) == {owner, part, user}
        manager.remove_items(owner)
        assert manager.all_items == []

    def testOptionalFieldKeepsHolder(self, manager):
        holder = OptionalHolder()
        manager.register_item(None, holder)
        first, second = stored(manager, "first", "second")
        holder.data = manager.add_reference(holder, first)
        holder.items.append(manager.add_reference(holder, second))

        manager.remove_items(first, second)
        assert manager.all_items == [holder]
        assert holder.data is None
        assert list(holder.items) == []

    def testRemovedHolderReleasesItsFields(self, manager):
        (item,) = stored(manager, "item")
        holder = Holder()
        manager.register_item(None, holder)
        holder.data = manager.add_reference(holder, item)
        holder.items.append(manager.register_item(holder, Item("owned")))

        manager.remove_items(item)
        assert manager.all_items == []
        assert holder.data is None
        assert list(holder.items) == []

    def testSurvivingHolderShieldsItsUsers(self, manager):
        outer, holder = stored(manager, "outer", "holder")
        manager.add_reference(outer, holder)
        owned = Item("owned")
        manager.register_item(holder, owned)

        manager.remove_items(owned)
        assert manager.all_items == [outer, holder]
        assert manager.references_of(outer) == [holder]

    def testHolderIsRemovedIfItRequiresAnythingRemoved(self, manager, events):
        # holder can do without item, but not without middle, which requires item.
        item, middle = stored(manager, "item", "middle")
        holder = OptionalHolder()
        manager.register_item(None, holder)
        holder.data = manager.add_reference(holder, item)
        holder.owned = manager.register_item(holder, Item("owned"))
        manager.add_reference(middle, item)
        manager.add_reference(holder, middle)

        assert set(manager.would_remove(item)) == {item, middle, holder, holder.owned.get()}
        manager.remove_items(item)
        assert manager.all_items == []
        assert events.of("item_changed") == []  # holder lost an optional reference, but is removed too.

    def testRemovingSeveralAtOnce(self, manager, events):
        first, second, other = stored(manager, "first", "second", "other")
        holder = OptionalHolder()
        manager.register_item(None, holder)
        holder.items.extend(manager.add_reference(holder, item) for item in (first, second))

        assert set(manager.would_remove(first, second)) == {first, second}
        manager.remove_items(first, second)
        assert manager.all_items == [other, holder]
        assert holder.items.targets == []
        assert events.of("item_changed") == [(holder,)]  # Once, though it lost two references.

    def testWouldRemoveChangesNothing(self, manager, events):
        holder, item = stored(manager, "holder", "item")
        manager.add_reference(holder, item)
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
        manager.register_item(holder, middle)
        manager.register_item(middle, leaf)

        manager.remove_items(holder)
        # A holder's targets are removed before the holder itself.
        assert events.of("item_removed") == [(leaf,), (middle,), (holder,)]
        assert manager.all_items == []

    def testRegisterOwnedOwnsTargetWithoutShowingIt(self, manager, events):
        (holder,) = stored(manager, "holder")
        owned, item = Item("owned"), Item("item")
        manager.register_item(None, item)
        manager.register_item(holder, owned)
        manager.add_reference(owned, item)
        assert owned not in manager.all_items
        assert events.of("item_added") == [(holder,), (item,)]

        manager.remove_items(holder)
        assert not manager.is_stored(owned)
        assert manager.is_stored(item)

    def testRegisterOwnedRejectsStoredTarget(self, manager):
        holder, item = stored(manager, "holder", "item")
        with pytest.raises(AssertionError):
            manager.register_item(holder, item)


class SignalTest:
    def testFailingReceiverDoesNotInterruptUpdate(self, manager, caplog):
        holder, item = stored(manager, "holder", "item")
        manager.add_reference(holder, item)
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
        NewDataManager().register_item(None, Item())
        assert events.events == []


class ThreadTest:
    def testModifyingFromAnotherThreadFails(self, manager):
        holder, item = stored(manager, "holder", "item")
        ref = manager.add_reference(holder, item)
        modifications = {
            "register_item(None)": lambda: manager.register_item(None, Item()),
            "remove_items": lambda: manager.remove_items(item),
            "add_reference": lambda: manager.add_reference(item, holder),
            "register_item": lambda: manager.register_item(holder, Item()),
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
    manager.register_item(None, holder)
    return holder


class ReferenceFieldTest:
    def testDefaultsToNone(self):
        assert Holder().data is None

    def testAssigningReleasesPreviousReference(self, manager, holder):
        first, second = stored(manager, "first", "second")
        holder.data = manager.add_reference(holder, first)
        holder.data = manager.add_reference(holder, second)
        assert manager.references_of(holder) == [second]

        holder.data = None
        assert manager.references_of(holder) == []

    def testReassigningSameReferenceKeepsIt(self, manager, holder):
        (item,) = stored(manager, "item")
        holder.data = manager.add_reference(holder, item)
        holder.data = holder.data
        assert holder.data.get() is item

    def testFieldsAreIndependentPerInstance(self, manager):
        first, second = Holder(), Holder()
        (item,) = stored(manager, "item")
        manager.register_item(None, first)
        first.data = manager.add_reference(first, item)
        assert second.data is None

    def testReleasingElsewhereClearsFields(self, manager, holder):
        first, second = stored(manager, "first", "second")
        holder.data = manager.add_reference(holder, first)
        holder.items.append(manager.add_reference(holder, second))
        holder.data.release()
        holder.items[0].release()
        assert holder.data is None
        assert list(holder.items) == []
        assert manager.references_of(holder) == []

    def testReferenceCanBeInOnlyOneField(self, manager, holder):
        (item,) = stored(manager, "item")
        holder.data = manager.add_reference(holder, item)
        with pytest.raises(AssertionError):
            holder.items.append(holder.data)


class ReferenceListTest:
    @pytest.fixture
    def filled(self, manager, holder):
        items = stored(manager, "a", "b", "c")
        holder.items.extend(manager.add_reference(holder, item) for item in items)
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
        holder.items[0] = manager.add_reference(holder, filled[2])
        assert manager.references_of(holder) == [filled[1], filled[2], filled[2]]
        assert holder.items.targets == [filled[2], filled[1], filled[2]]

    def testClearReleasesAll(self, manager, holder, filled):
        holder.items.clear()
        assert manager.references_of(holder) == []

    def testReferenceCanBeInListOnlyOnce(self, manager, holder):
        (item,) = stored(manager, "item")
        ref = manager.add_reference(holder, item)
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
        ref = manager.add_reference(holder, item)
        assert not isinstance(ref, OwnedReference) and ref.required
        assert not manager.owns(holder, item)

    def testOwnedTargetsAreOptional(self, manager):
        (holder,) = stored(manager, "holder")
        owned = Item("owned")
        ref = manager.register_item(holder, owned)
        assert isinstance(ref, OwnedReference) and not ref.required
        assert manager.owns(holder, owned)

    def testOwnsOnlyConcernsThatHolder(self, manager):
        first, second = stored(manager, "first", "second")
        owned = Item("owned")
        manager.register_item(first, owned)
        manager.add_reference(second, owned)
        assert manager.owns(first, owned)
        assert not manager.owns(second, owned)
        assert not manager.owns(Item(), owned)

    def testFieldsOverrideRequired(self, manager):
        holder = OptionalHolder()
        manager.register_item(None, holder)
        first, second, third = stored(manager, "first", "second", "third")
        holder.data = manager.add_reference(holder, first)
        holder.items.append(manager.add_reference(holder, second))
        holder.items[0:1] = [manager.add_reference(holder, third)]
        assert not holder.data.required
        assert not holder.items[0].required

    def testOwnedReferenceCantBeRequired(self, manager, holder):
        refs = ReferenceList(required=True)
        with pytest.raises(AssertionError):
            refs.append(manager.register_item(holder, Item("owned")))

    def testListAppliesRequiredToInitialReferences(self, manager, holder):
        (item,) = stored(manager, "item")
        refs = ReferenceList([manager.add_reference(holder, item)], required=False)
        assert not refs[0].required

    def testFieldsWithoutSettingKeepDefault(self, manager, holder):
        (item,) = stored(manager, "item")
        holder.data = manager.add_reference(holder, item)
        holder.items.append(manager.register_item(holder, Item("owned")))
        assert holder.data.required
        assert not holder.items[0].required


class TransferOwnershipTest:
    def testTransferredTargetIsBorrowedTopLevelItem(self, manager, events):
        (holder,) = stored(manager, "holder")
        output = Item("output")
        ref = manager.register_item(holder, output, transfer_ownership=True)
        assert ref.get() is output and isinstance(ref, IndependentReference) and not ref.required
        assert not manager.owns(holder, output)
        assert manager.all_items == [holder, output]
        assert manager.references_of(holder) == [output]
        assert events.of("item_added")[-1] == (output,)
        assert events.of("reference_added") == [(holder, output, IndependentReference)]

    def testTransferredTargetOutlivesHolder(self, manager, holder):
        output = Item("output")
        holder.data = manager.register_item(holder, output, transfer_ownership=True)
        manager.remove_items(holder)
        assert manager.is_stored(output)
        assert manager.dependents_of(output) == []

    def testReplacingTransferredTargetKeepsOldOne(self, manager, holder):
        first, second = Item("first"), Item("second")
        holder.data = manager.register_item(holder, first, transfer_ownership=True)
        holder.data = manager.register_item(holder, second, transfer_ownership=True)
        assert manager.is_stored(first)
        assert manager.references_of(holder) == [second]

    def testRemovingTransferredTargetKeepsHolder(self, manager, holder):
        output = Item("output")
        holder.data = manager.register_item(holder, output, transfer_ownership=True)
        manager.remove_items(output)
        assert manager.is_stored(holder)
        assert holder.data is None

    def testTransferredTargetCantBeRequired(self, manager, holder):
        refs = ReferenceList(required=True)
        with pytest.raises(AssertionError):
            refs.append(manager.register_item(holder, Item("output"), transfer_ownership=True))

    def testTransferringStoredItemFails(self, manager):
        holder, item = stored(manager, "holder", "item")
        with pytest.raises(AssertionError):
            manager.register_item(holder, item, transfer_ownership=True)


def testDataManagerDoesNotImportQt():
    code = "import sys, sas.data_manager; print(any(m.startswith('PySide6') for m in sys.modules))"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "False"
