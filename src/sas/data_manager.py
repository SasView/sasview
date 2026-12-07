"""The central storage of all data in SasView."""
import logging
import threading
from typing import TypeVar, cast

from blinker import Signal

from sas.data_references import DataNode, DataReference, OnRemoved, OwnedReference
from sas.stored_item import StoredItem
from sas.tracked_objects import SasDataItem, TrendItem

logger = logging.getLogger(__name__)

T = TypeVar('T', bound=StoredItem)


def _send(signal: Signal, sender: object, **kwargs: object):
    """Like `signal.send`, but exceptions raised by receivers are logged, so a failing receiver interrupts neither the
    other receivers nor the update."""
    for receiver in signal.receivers_for(sender):
        try:
            receiver(sender, **kwargs)
        except Exception:
            logger.exception("Error in data manager receiver %r", receiver)


class NewDataManager:
    """Stores all data in SasView. Changes are announced through the blinker signals set up in `__init__`, whose sender
    is the object they are about, so `connect(receiver, sender=obj)` listens to a single object. Receivers are held
    weakly, so connect bound methods or functions, not lambdas."""

    def __init__(self):
        # Keyed by id, since stored objects aren't necessarily hashable. The nodes keep the objects alive, so ids aren't reused.
        self._nodes: dict[int, DataNode] = {}
        self._thread_id = threading.get_ident()  # The only thread allowed to modify the data manager.

        self.data_added = Signal()  # (datum): datum was added to the top level.
        self.data_removed = Signal()  # (datum): datum was removed, after the references it held were released.
        self.reference_added = Signal()  # (holder, target=target): holder now references target.
        self.reference_removed = Signal()  # (holder, target=target): holder no longer references target.
        self.data_changed = Signal()  # (datum): datum changed.

    # Internals

    def _assert_owning_thread(self):
        assert threading.get_ident() == self._thread_id, (
            "The data manager was modified from a thread other than the one that created it (the GUI thread). "
            "Pass the results to the GUI thread first, e.g. through a Qt signal.")

    def _node(self, data: StoredItem) -> DataNode:
        node = self._nodes.get(id(data))
        assert node is not None, f"{data!r} is not tracked by the data manager."
        return node

    def _reference_released(self, ref: DataReference):
        """Called by a node once it has released ref."""
        _send(self.reference_removed, ref._holder.data, target=ref._target.data)

    def _node_removed(self, node: DataNode):
        """Called by a node once it is removed and has released all references from and to it."""
        del self._nodes[id(node.data)]
        _send(self.data_removed, node.data)

    def _holders_changed(self, holders: list[DataNode]):
        """Called once a removal is done, with the holders that stayed but lost references."""
        for holder in holders:
            self.notify_changed(holder.data)

    # Modification

    def add_data(self, data: StoredItem):
        """Store data at the top level."""
        self._assert_owning_thread()
        node = self._nodes.get(id(data))
        if node is None:
            node = self._nodes[id(data)] = DataNode(self, data)
        elif node.top_level:
            return
        node.top_level = True
        _send(self.data_added, data)

    def remove_data(self, *data: StoredItem):
        """Remove data, along with what `removal_of` lists and whatever only removed objects used. Other holders lose
        their references to it, and are sent `data_changed`."""
        self._assert_owning_thread()
        DataNode.remove_all([self._node(datum) for datum in data])

    def removal_of(self, *data: StoredItem) -> list[StoredItem]:
        """What `remove_data(*data)` would remove (see `DataNode.removal_of`). Nothing is changed."""
        return [node.data for node in DataNode.removal_of([self._node(datum) for datum in data])]

    def reference[U: StoredItem](self, holder: StoredItem, target: U, on_removed: OnRemoved) -> DataReference[U]:
        """A new reference through which holder borrows target, both already stored. The caller owns it: when it must go,
        because holder or target is removed, on_removed is called with it and must release it (see `OnRemoved`). Call
        `notify_changed(holder)` once holder has stored it."""
        return self._reference(holder, target, DataReference, on_removed)

    def register_owned[U: StoredItem](self, holder: StoredItem, target: U, on_removed: OnRemoved) -> OwnedReference[U]:
        """Store target, a new object, as part of holder, and return the reference through which holder owns it, with
        on_removed as for `reference`. target is removed along with its last holder. Use `reference` for objects that
        are already stored."""
        self._assert_owning_thread()
        assert not self.is_tracked(target), f"{target!r} is already tracked by the data manager."
        self._node(holder)
        self._nodes[id(target)] = DataNode(self, target)
        return cast(OwnedReference[U], self._reference(holder, target, OwnedReference, on_removed))

    def _reference(self, holder: StoredItem, target: StoredItem, kind: type[DataReference],
                   on_removed: OnRemoved) -> DataReference:
        self._assert_owning_thread()
        holder_node = self._node(holder)
        target_node = self._node(target)
        ref = holder_node.link(target_node, kind, on_removed)
        _send(self.reference_added, holder, target=target)
        return ref

    def notify_changed(self, data: StoredItem):
        """Send `data_changed` for data."""
        self._assert_owning_thread()
        _send(self.data_changed, data)

    def register_trend(self, trend: TrendItem, data: list[SasDataItem]):
        """Store trend at the top level, borrowing the items of data that hold the trend's data. The trend may have left
        out some of the data it was made from."""
        used = [datum for datum in data if any(datum.sas_data is kept for kept in trend.trend.data)]
        assert len(used) == len(trend.trend.data), "data must include the item holding each of the trend's data."
        self.add_data(trend)
        for datum in used:
            trend.data.append(self.reference(trend, datum, trend.data.remove))

    # Queries. These treat objects that aren't stored as having no references.

    def is_tracked(self, data: StoredItem) -> bool:
        return id(data) in self._nodes

    def references_of(self, holder: StoredItem, of_type: type[T] = StoredItem) -> list[T]:
        """The objects of type of_type which holder references."""
        node = self._nodes.get(id(holder))
        if node is None:
            return []
        return [ref._target.data for ref in node.references if isinstance(ref._target.data, of_type)]

    def owns(self, holder: StoredItem, target: StoredItem) -> bool:
        """Whether target is part of holder (see `OwnedReference`)."""
        node = self._nodes.get(id(holder))
        if node is None:
            return False
        return any(isinstance(ref, OwnedReference) and ref._target.data is target for ref in node.references)

    def dependents_of(self, target: StoredItem, of_type: type[T] = StoredItem) -> list[T]:
        """The objects of type of_type which reference target."""
        node = self._nodes.get(id(target))
        if node is None:
            return []
        return [ref._holder.data for ref in node.dependents if isinstance(ref._holder.data, of_type)]

    def all_dependents_of(self, target: StoredItem, of_type: type[T] = StoredItem) -> list[T]:
        """The objects of type of_type which use target, directly or through other objects, each before the ones it uses."""
        node = self._nodes.get(id(target))
        if node is None:
            return []
        ordered: list[DataNode] = []
        visited: set[int] = set()

        def visit(node: DataNode):
            for ref in node.dependents:
                holder = ref._holder
                if id(holder) not in visited:
                    visited.add(id(holder))
                    # References can't form cycles, so this ends, and puts every holder of a node before the node itself.
                    visit(holder)
                    ordered.append(holder)

        visit(node)
        return [node.data for node in ordered if isinstance(node.data, of_type)]

    @property
    def all_data(self) -> list[StoredItem]:
        """The top-level items, in the order they were first stored."""
        return [node.data for node in self._nodes.values() if node.top_level]

    def data_of_type(self, data_type: type[T]) -> list[T]:
        """The top-level items of type data_type."""
        return [datum for datum in self.all_data if isinstance(datum, data_type)]

    @property
    def default_new_trend_name(self) -> str:
        trend_number = len(self.data_of_type(TrendItem)) + 1
        return f"Trend #{trend_number}"
