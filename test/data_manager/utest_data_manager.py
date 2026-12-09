"""Tests for the Qt-free data manager and the references holders keep to stored objects."""
import subprocess
import sys
from dataclasses import dataclass, field
from functools import partial

import pytest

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
        manager.register_item(None, item)
    return items


class TopLevelTest:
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

    def testRemovingSendsSignalOnceItsReferencesAreReleased(self, manager, events):
        holder, item = stored(manager, "holder", "item")
        manager.add_reference(holder, item)
        manager.remove_items(holder)
        assert events.events[-2:] == [("reference_removed", holder, item, Reference), ("item_removed", holder)]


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

        manager.remove_items(item)
        assert manager.all_items == []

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


class ReferenceListTest:
    @pytest.fixture
    def filled(self, manager, holder):
        items = stored(manager, "a", "b", "c")
        holder.items.extend(manager.add_reference(holder, item) for item in items)
        return items

    def testRemovingReleases(self, manager, holder, filled):
        del holder.items[1]
        assert manager.references_of(holder) == [filled[0], filled[2]]

    def testReplacingReleases(self, manager, holder, filled):
        holder.items[0] = manager.add_reference(holder, filled[2])
        assert manager.references_of(holder) == [filled[1], filled[2], filled[2]]
        assert holder.items.targets == [filled[2], filled[1], filled[2]]


@dataclass(eq=False)
class OptionalHolder(Item):
    """A holder that can do without the data it borrows."""
    name: str = "optional holder"
    data: Reference[Item] | None = ReferenceField(required=False)
    items: ReferenceList[Item] = field(default_factory=partial(ReferenceList, required=False))
    owned: OwnedReference[Item] | None = ReferenceField()


class TransferOwnershipTest:
    def testTransferredTargetOutlivesHolder(self, manager, holder):
        output = Item("output")
        holder.data = manager.register_item(holder, output, transfer_ownership=True)
        manager.remove_items(holder)
        assert manager.is_stored(output)
        assert manager.dependents_of(output) == []

    def testRemovingTransferredTargetKeepsHolder(self, manager, holder):
        output = Item("output")
        holder.data = manager.register_item(holder, output, transfer_ownership=True)
        manager.remove_items(output)
        assert manager.is_stored(holder)
        assert holder.data is None
