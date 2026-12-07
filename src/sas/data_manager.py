"""Bookkeeping of all the data loaded into SasView, and of which objects use
which.

Objects are tracked with `shared_ptr`-like semantics. An object (the holder)
using another tracked object (the target) does so through a `DataReference`,
obtained from `NewDataManager.reference` and kept in one of the holder's
`ReferenceField`s or `ReferenceList`s (see `sas.data_references`), which
release it when it is replaced or removed. The data explorer itself holds a
reference to every top-level item. An object stays tracked as long as anything
references it. Once nothing does, it is destroyed, releasing its own references
in turn. Callers only deal with their own objects and references, never with
how the data manager stores them.

Objects that belong to another tracked object rather than to the explorer, such
as a perspective's result plots, are tracked with `NewDataManager.register_owned`
instead of `add_data`, so they die with their holder. The holder owns them,
whereas targets referenced with `NewDataManager.reference` are borrowed.

Removing an object with `remove_data` asks each holder using it whether it can
do without it. Those that can just lose their references to it; the rest are
removed too, asking their own holders in turn. So nothing ever references
removed data. By default, a holder can do without what it owns but not without
what it borrows (see `sas.data_references`).

Values owned by a single object, which are never shared or shown in the
explorer, are kept as plain fields rather than references.

This module must not depend on Qt. The GUI integrates with the data manager by
connecting receivers to its signals (see `NewDataManager`).

The data manager is not thread safe. It must only be modified from the thread
that created it (in practice the GUI thread), since receivers run synchronously
on the thread that modified it, and would otherwise update widgets from another
thread. This is asserted on every modification. Work finishing in a worker
thread must hand its results to the GUI thread first, e.g. through a Qt signal.
"""
import logging
import threading
from typing import TypeVar, cast

from blinker import Signal

from sasdata.data import SasData, SasMeasurement
from sasdata.trend import Trend

from sas.data_references import DataReference, OwnedReference, RemovalAware
from sas.refactored_plotting.PlotModifiers import PlotModifier
from sas.tracked_objects import TrackedFit, TrackedPlot

logger = logging.getLogger(__name__)

# The data types known to the data manager. The GUI may track further objects
# (e.g. perspectives), which the data manager treats as opaque.
TrackedData = SasData | SasMeasurement | Trend | TrackedFit | TrackedPlot | PlotModifier

T = TypeVar('T')


def _send(signal: Signal, sender: object, **kwargs: object):
    """Like `signal.send`, but an exception raised by a receiver is logged
    rather than propagated, so it neither stops the remaining receivers nor
    interrupts the data manager halfway through an update."""
    for receiver in signal.receivers_for(sender):
        try:
            receiver(sender, **kwargs)
        except Exception:
            logger.exception("Error in data manager receiver %r", receiver)


class _Node:
    """Internal wrapper around a tracked object, recording the references from
    and to it. Only modified through `NewDataManager._link` and `_unlink`, which
    keep both sides consistent."""
    __slots__ = ("data", "references", "dependents")

    def __init__(self, data: object):
        self.data = data
        # The references this node holds, in the order they were made.
        self.references: list[DataReference] = []
        # The references to this node.
        self.dependents: list[DataReference] = []


class NewDataManager:
    """Tracks data, and the references between them.

    Signals (blinker). The sender is the object the signal is about, so a
    receiver can listen for a single object with `connect(receiver, sender=obj)`.
    Receivers are held by weak reference, so connect bound methods or functions,
    not lambdas (which would be garbage collected straight away).
        data_added(datum): datum was added to the top level of the explorer.
        data_removed(datum): datum was removed from the top level of the
            explorer. data_destroyed follows.
        reference_added(holder, target=target): holder now references target.
        reference_removed(holder, target=target): holder no longer references
            target.
        data_destroyed(datum): nothing references datum any more, so it is no
            longer tracked. Anything showing it should be closed.
        data_changed(datum): a tracked datum changed, and anything displaying it
            should be updated. Triggered by `notify_changed`.
    """

    def __init__(self):
        # The root's references are the top-level items of the explorer.
        self._root = _Node(None)
        # Keyed by id, since tracked objects aren't necessarily hashable. The
        # nodes keep the objects alive, so ids can't be reused while tracked.
        self._nodes: dict[int, _Node] = {}
        # The only thread allowed to modify the data manager.
        self._thread_id = threading.get_ident()

        # Per instance rather than blinker's global named signals, so separate
        # data managers (e.g. in tests) don't share receivers.
        self.data_added = Signal()
        self.data_removed = Signal()
        self.reference_added = Signal()
        self.reference_removed = Signal()
        self.data_destroyed = Signal()
        self.data_changed = Signal()

    # Internals

    def _assert_owning_thread(self):
        assert threading.get_ident() == self._thread_id, (
            "The data manager was modified from a thread other than the one that created it (the GUI thread). "
            "Pass the results to the GUI thread first, e.g. through a Qt signal.")

    def _node(self, data: object) -> _Node:
        node = self._nodes.get(id(data))
        if node is None:
            raise ValueError(f"{data!r} is not tracked by the data manager.")
        return node

    def _link(self, holder: _Node, target: _Node, kind: type[DataReference] = DataReference) -> DataReference:
        ref = kind(self, holder, target)
        holder.references.append(ref)
        target.dependents.append(ref)
        return ref

    @staticmethod
    def _unlink(ref: DataReference):
        ref._holder.references.remove(ref)
        ref._target.dependents.remove(ref)
        ref._released = True

    @staticmethod
    def _reaches(start: _Node, goal: _Node) -> bool:
        """Whether goal can be reached from start by following references."""
        to_visit = [start]
        visited: set[int] = set()
        while to_visit:
            node = to_visit.pop()
            if node is goal:
                return True
            if id(node) not in visited:
                visited.add(id(node))
                to_visit.extend(ref._target for ref in node.references)
        return False

    def _root_reference(self, node: _Node) -> DataReference | None:
        return next((ref for ref in node.dependents if ref._holder is self._root), None)

    def _release(self, ref: DataReference):
        self._assert_owning_thread()
        self._unlink(ref)
        if ref._holder is self._root:
            _send(self.data_removed, ref._target.data)
        else:
            _send(self.reference_removed, ref._holder.data, target=ref._target.data)
        self._destroy_if_unused(ref._target)

    def _destroy_if_unused(self, node: _Node):
        if node.dependents:
            return
        for ref in list(node.references):
            self._release(ref)
        del self._nodes[id(node.data)]
        _send(self.data_destroyed, node.data)

    # Modification

    def add_data(self, data: object):
        """Add data to the top level of the explorer, tracking it if it isn't
        already."""
        self._assert_owning_thread()
        node = self._nodes.get(id(data))
        if node is None:
            node = self._nodes[id(data)] = _Node(data)
        elif self._root_reference(node) is not None:
            return
        self._link(self._root, node)
        _send(self.data_added, data)

    def remove_data(self, *data: object):
        """Remove data, along with every holder that can't do without something
        removed (see `removal_of`). Holders that can do without it stay, and
        only lose their references to it, after which they are sent
        `data_changed`. Whatever only the removed objects used is destroyed as
        well. Nothing is left referencing removed data.

        Removing several objects in one call lets holders judge losing them all
        at once, e.g. a plot can lose one of its datasets but not both."""
        self._assert_owning_thread()
        removed = self._removal([self._node(datum) for datum in data])
        removed_ids = {id(node) for node in removed}

        # Holders that stay just lose their references to what is removed.
        survivors: list[_Node] = []
        for node in removed:
            for ref in list(node.dependents):
                holder = ref._holder
                if holder is self._root or id(holder) in removed_ids:
                    continue
                if not any(holder is survivor for survivor in survivors):
                    survivors.append(holder)
                self._release(ref)

        # Users come first, so each object is unused by the time it is removed.
        for node in removed:
            if self._nodes.get(id(node.data)) is not node:
                # Already destroyed, along with something removed before it.
                continue
            root_reference = self._root_reference(node)
            if root_reference is not None:
                self._release(root_reference)
            else:
                self._destroy_if_unused(node)

        for survivor in survivors:
            self.notify_changed(survivor.data)

    def removal_of(self, *data: object) -> list[object]:
        """What `remove_data(*data)` would remove: data, and every holder that
        can't do without something removed, users before the objects they use.
        A holder can do without targets if none of them is required (see
        `DataReference.required`), unless it decides for itself (see
        `RemovalAware`). Holders are asked, but nothing is changed."""
        return [node.data for node in self._removal([self._node(datum) for datum in data])]

    def _survives(self, holder: _Node, lost: list[DataReference]) -> bool:
        if isinstance(holder.data, RemovalAware):
            return holder.data.survives_losing(lost)
        return not any(ref.required for ref in lost)

    def _removal(self, nodes: list[_Node]) -> list[_Node]:
        """The nodes removing nodes takes with it (see `removal_of`), users first."""
        removed: dict[int, _Node] = {}
        to_ask: list[_Node] = []

        def remove(node: _Node):
            if id(node) not in removed:
                removed[id(node)] = node
                to_ask.extend(ref._holder for ref in node.dependents if ref._holder is not self._root)

        for node in nodes:
            remove(node)
        # A holder is asked again whenever it loses something more. Since
        # losing more never saves a holder, this ends with the same result
        # whatever order the holders are asked in.
        while to_ask:
            holder = to_ask.pop(0)
            if id(holder) in removed:
                continue
            lost = [ref for ref in holder.references if id(ref._target) in removed]
            if not self._survives(holder, lost):
                remove(holder)

        ordered: list[_Node] = []
        visited: set[int] = set()

        def visit(node: _Node):
            if id(node) in visited:
                return
            visited.add(id(node))
            # References can't form cycles, so this ends, and puts every
            # removed holder of a node before the node itself.
            for ref in node.dependents:
                if id(ref._holder) in removed:
                    visit(ref._holder)
            ordered.append(node)

        for node in removed.values():
            visit(node)
        return ordered

    def reference[U](self, holder: object, target: U) -> DataReference[U]:
        """A new reference through which holder borrows target. Both must
        already be tracked.

        reference_added is sent before holder has stored the reference, so
        call `notify_changed(holder)` once holder is filled in, for anything
        showing it to catch up (e.g. its name in the explorer)."""
        return self._reference(holder, target, DataReference)

    def register_owned[U](self, holder: object, target: U) -> OwnedReference[U]:
        """Register target, a new object, as part of holder, and return the
        reference through which holder owns it. Unlike `add_data`, target isn't
        added to the top level of the explorer, so it is destroyed along with
        its last holder. holder must already be tracked, and target must not
        be. To use an object that is already tracked, use `reference`."""
        self._assert_owning_thread()
        if self.is_tracked(target):
            raise ValueError(f"{target!r} is already tracked by the data manager.")
        self._node(holder)
        self._nodes[id(target)] = _Node(target)
        return cast(OwnedReference[U], self._reference(holder, target, OwnedReference))

    def _reference(self, holder: object, target: object, kind: type[DataReference]) -> DataReference:
        self._assert_owning_thread()
        holder_node = self._node(holder)
        target_node = self._node(target)
        # A cycle would keep its members alive forever.
        if self._reaches(target_node, holder_node):
            raise ValueError(f"{target!r} already depends on {holder!r}.")
        ref = self._link(holder_node, target_node, kind)
        _send(self.reference_added, holder, target=target)
        return ref

    def notify_changed(self, data: object):
        """Tell everything displaying data that it should be updated."""
        self._assert_owning_thread()
        _send(self.data_changed, data)

    def register_trend(self, trend: Trend):
        # Trends come from sasdata, so they can't hold references themselves.
        # Their references are only kept here, and released when the trend is
        # destroyed.
        self.add_data(trend)
        for datum in trend.data:
            self.reference(trend, datum)

    # Queries. These treat untracked objects as having no references.

    def is_tracked(self, data: object) -> bool:
        return id(data) in self._nodes

    def references_of(self, holder: object, of_type: type[T] = object) -> list[T]:
        """The objects of type of_type which holder references."""
        node = self._nodes.get(id(holder))
        if node is None:
            return []
        return [ref._target.data for ref in node.references if isinstance(ref._target.data, of_type)]

    def owns(self, holder: object, target: object) -> bool:
        """Whether target is part of holder (see `OwnedReference`), rather than
        borrowed from elsewhere or not used by holder at all."""
        node = self._nodes.get(id(holder))
        if node is None:
            return False
        return any(isinstance(ref, OwnedReference) and ref._target.data is target for ref in node.references)

    def dependents_of(self, target: object, of_type: type[T] = object) -> list[T]:
        """The objects of type of_type which reference target."""
        node = self._nodes.get(id(target))
        if node is None:
            return []
        return [ref._holder.data for ref in node.dependents
                if ref._holder is not self._root and isinstance(ref._holder.data, of_type)]

    def all_dependents_of(self, target: object, of_type: type[T] = object) -> list[T]:
        """The objects of type of_type which use target, directly or through
        other objects. Each object comes before the objects it uses. Not all of
        them are necessarily removed along with target; see `removal_of`."""
        node = self._nodes.get(id(target))
        if node is None:
            return []
        ordered: list[_Node] = []
        visited: set[int] = set()

        def visit(node: _Node):
            for ref in node.dependents:
                holder = ref._holder
                if holder is not self._root and id(holder) not in visited:
                    visited.add(id(holder))
                    # References can't form cycles, so this ends, and puts
                    # every holder of a node before the node itself.
                    visit(holder)
                    ordered.append(holder)

        visit(node)
        return [node.data for node in ordered if isinstance(node.data, of_type)]

    @property
    def all_data(self) -> list[object]:
        """The top-level items of the explorer."""
        return [ref._target.data for ref in self._root.references]

    def data_of_type(self, data_type: type[T]) -> list[T]:
        """The top-level items of the explorer of type data_type."""
        return [ref._target.data for ref in self._root.references if isinstance(ref._target.data, data_type)]

    @property
    def default_new_trend_name(self) -> str:
        trend_number = len(self.data_of_type(Trend)) + 1
        return f"Trend #{trend_number}"
