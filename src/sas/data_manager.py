"""The central storage of all data in SasView."""
import logging
import threading
from typing import Literal, TypeVar, overload

from blinker import Signal

from sas.data_references import IndependentReference, ItemNode, OwnedReference, Reference
from sas.stored_item import ItemCategory, StoredItem

logger = logging.getLogger(__name__)

T = TypeVar('T', bound=StoredItem)


class _Root(StoredItem):
    """The item of the data manager's root node, which owns the top-level items. It is never shown or sent."""

    @property
    def display_name(self) -> str:
        return "SasView"

    @property
    def category(self) -> ItemCategory:
        assert False, "The data manager's root has no category."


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
        self._nodes: dict[int, ItemNode] = {}
        # Owns the top-level items. It isn't one of the stored nodes, so it can't be referenced or removed.
        self._root = ItemNode(self, _Root())
        self._thread_id = threading.get_ident()  # The only thread allowed to modify the data manager.

        self.item_added = Signal()  # (item): item was added to the top level.
        self.item_removed = Signal()  # (item): item was removed, after the references it held were released.
        # For the reference signals, kind is the type of the reference (see `Reference`).
        self.reference_added = Signal()  # (holder, target=target, kind=kind): holder now references target.
        self.reference_removed = Signal()  # (holder, target=target, kind=kind): holder no longer references target.
        self.item_changed = Signal()  # (item): item changed.

    # Internals

    def _assert_owning_thread(self):
        assert threading.get_ident() == self._thread_id, (
            "The data manager was modified from a thread other than the one that created it (the GUI thread). "
            "Pass the results to the GUI thread first, e.g. through a Qt signal.")

    def _node(self, item: StoredItem) -> ItemNode:
        node = self._nodes.get(id(item))
        assert node is not None, f"{item!r} is not stored in the data manager."
        return node

    def _release(self, ref: Reference):
        """Release ref for its holder; see `Reference.release`. Releasing a top-level item's reference from the root
        removes the item, as `remove_items` does."""
        self._assert_owning_thread()
        if ref._downstream is self._root and self.is_stored(ref._upstream.item):
            self.remove_items(ref._upstream.item)  # Releases ref along with the item's other references.
            return
        if ref._on_released is not None:
            ref._on_released()
        ref._downstream.release(ref)

    def _reference_released(self, ref: Reference):
        """Called by a node once it has released ref."""
        if ref._downstream is not self._root:  # The root's references end with their target, announced by item_removed.
            _send(self.reference_removed, ref._downstream.item, target=ref._upstream.item, kind=type(ref))

    def _unstore(self, node: ItemNode):
        """Called by a node when its removal starts."""
        del self._nodes[id(node.item)]

    def _node_removed(self, node: ItemNode):
        """Called by a node once it is removed and has released all references from and to it."""
        _send(self.item_removed, node.item)

    # Modification

    def remove_items(self, *items: StoredItem):
        """Remove items, along with what `would_remove` lists and the parts of everything removed. Other holders lose
        their references to them, and are sent `item_changed`."""
        self._assert_owning_thread()
        nodes = [self._node(item) for item in items]
        removed: set[ItemNode] = set().union(*(node.would_remove() for node in nodes))
        changed = {ref._downstream for node in removed for ref in node.dependents} - removed - {self._root}
        for node in nodes:
            node.remove()
        for holder in changed:
            self.notify_changed(holder.item)

    def would_remove(self, *items: StoredItem) -> list[StoredItem]:
        """What `remove_items(*items)` would remove: items and every holder that requires something removed (see
        `Reference.required`). Parts removed along with their owner aren't listed. Nothing is changed."""
        nodes = [self._node(item) for item in items]
        found: set[ItemNode] = set().union(*(node.would_remove() for node in nodes))
        return [node.item for node in found if node in nodes or node.owner not in found]

    def get_reference[U: StoredItem](self, holder: StoredItem, target: U) -> Reference[U]:
        """A new reference through which holder borrows target, both already stored. Store it in a `ReferenceField` or
        `ReferenceList` of holder, which stops holding it when it is released, including when holder or target is
        removed. Call `notify_changed(holder)` once holder has stored it."""
        return self._reference(holder, target, Reference)

    @overload
    def register_item[U: StoredItem](self, holder: StoredItem | None, target: U, *,
                                     transfer_ownership: Literal[False] = False) -> OwnedReference[U]: ...
    @overload
    def register_item[U: StoredItem](self, holder: StoredItem, target: U, *,
                                     transfer_ownership: Literal[True]) -> IndependentReference[U]: ...
    def register_item[U: StoredItem](self, holder: StoredItem | None, target: U, *,
                                     transfer_ownership: bool = False) -> Reference[U]:
        """Store target, a new object made by holder, and return the reference through which holder holds it, to be
        stored as for `get_reference`. By default target is part of holder, held through an `OwnedReference`, and is
        removed when holder releases that reference or is removed. Without a holder, target is a top-level item owned by the data manager, and
        releasing the returned reference removes it as `remove_items` does. With transfer_ownership, holder hands
        target over to the data manager: it is a top-level item, so it stays when holder is removed, and holder holds it
        through an `IndependentReference`. Use `get_reference` for objects that are already stored."""
        self._assert_owning_thread()
        assert not self.is_stored(target), f"{target!r} is already stored in the data manager."
        assert holder is not None or not transfer_ownership, "Without a holder, the data manager already owns target."
        if holder is not None:
            self._node(holder)  # Asserts that holder is stored, before anything is changed.
        target_node = self._nodes[id(target)] = ItemNode(self, target)
        if holder is not None and not transfer_ownership:
            return self._reference(holder, target, OwnedReference)
        root_ref = self._root.hold(target_node, OwnedReference)
        _send(self.item_added, target)
        if holder is None:
            return root_ref
        return self._reference(holder, target, IndependentReference)

    def _reference(self, holder: StoredItem, target: StoredItem, kind: type[Reference]) -> Reference:
        self._assert_owning_thread()
        holder_node = self._node(holder)
        target_node = self._node(target)
        ref = holder_node.hold(target_node, kind)
        _send(self.reference_added, holder, target=target, kind=kind)
        return ref

    def notify_changed(self, item: StoredItem):
        """Send `item_changed` for item."""
        self._assert_owning_thread()
        _send(self.item_changed, item)

    # Queries. These treat objects that aren't stored as having no references.

    def is_stored(self, item: StoredItem) -> bool:
        return id(item) in self._nodes

    def references_of(self, holder: StoredItem, of_type: type[T] = StoredItem) -> list[T]:
        """The objects of type of_type which holder references."""
        node = self._nodes.get(id(holder))
        if node is None:
            return []
        return [ref._upstream.item for ref in node.references if isinstance(ref._upstream.item, of_type)]

    def owns(self, holder: StoredItem, target: StoredItem) -> bool:
        """Whether target is part of holder (see `OwnedReference`)."""
        node = self._nodes.get(id(holder))
        if node is None:
            return False
        return any(isinstance(ref, OwnedReference) and ref._upstream.item is target for ref in node.references)

    def dependents_of(self, target: StoredItem, of_type: type[T] = StoredItem) -> list[T]:
        """The objects of type of_type which reference target."""
        node = self._nodes.get(id(target))
        if node is None:
            return []
        return [ref._downstream.item for ref in node.dependents
                if ref._downstream is not self._root and isinstance(ref._downstream.item, of_type)]

    def all_dependents_of(self, target: StoredItem, of_type: type[T] = StoredItem) -> list[T]:
        """The objects of type of_type which use target, directly or through other objects, each before the ones it uses."""
        node = self._nodes.get(id(target))
        if node is None:
            return []
        ordered: list[ItemNode] = []
        visited: set[ItemNode] = set()

        def visit(node: ItemNode):
            for ref in node.dependents:
                holder = ref._downstream
                if holder is not self._root and holder not in visited:
                    visited.add(holder)
                    # References can't form cycles, so this ends, and puts every holder of a node before the node itself.
                    visit(holder)
                    ordered.append(holder)

        visit(node)
        return [node.item for node in ordered if isinstance(node.item, of_type)]

    @property
    def all_items(self) -> list[StoredItem]:
        """The top-level items, in the order they were stored."""
        return [ref._upstream.item for ref in self._root.references]

    def items_of_type(self, item_type: type[T]) -> list[T]:
        """The top-level items of type item_type."""
        return [item for item in self.all_items if isinstance(item, item_type)]
