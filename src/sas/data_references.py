"""The graph of objects in the data manager: a node for each stored object, the references between them, and the
attributes that hold references."""
from collections.abc import Callable, Iterable, MutableSequence
from typing import TYPE_CHECKING, Any, overload

from sas.stored_item import StoredItem

if TYPE_CHECKING:
    from sas.data_manager import NewDataManager

# Called with a reference that must go, because its holder or target is removed; it must release the reference, e.g. by
# clearing the field holding it. None when there is nothing to clean up, so the reference is released directly.
type OnRemoved = Callable[[Reference], None] | None


class ItemNode:
    """A stored object, with the references it holds and the references to it (its dependents). Removing it also removes
    the holders that require it, and has the owners of all remaining references from and to it release them."""
    __slots__ = ("manager", "item", "sticky", "references", "dependents")

    def __init__(self, manager: "NewDataManager", item: StoredItem):
        self.manager = manager
        self.item = item
        self.sticky = False  # Whether the item stays stored even when nothing uses it.
        self.references: list[Reference] = []  # The references this node holds, in the order they were made.
        self.dependents: list[Reference] = []  # The references to this node.

    def link[R: Reference](self, target: "ItemNode", kind: type[R], on_removed: OnRemoved) -> R:
        """A new reference of type kind from this node to target. target must not already depend on this node, as a
        cycle would keep its members alive forever."""
        assert not target.reaches(self), f"{target.item!r} already depends on {self.item!r}."
        ref = kind(self, target, on_removed)
        self.references.append(ref)
        target.dependents.append(ref)
        return ref

    def reaches(self, goal: "ItemNode") -> bool:
        """Whether goal can be reached from this node by following references."""
        to_visit: list[ItemNode] = [self]
        visited: set[ItemNode] = set()
        while to_visit:
            node = to_visit.pop()
            if node is goal:
                return True
            if node not in visited:
                visited.add(node)
                to_visit.extend(ref._target for ref in node.references)
        return False

    def release(self, ref: "Reference"):
        """Drop ref, one of this node's references, and remove its target if nothing else uses it."""
        assert ref in self.references, "This reference has already been released."
        self.references.remove(ref)
        target = ref._target
        target.dependents.remove(ref)
        self.manager._reference_released(ref)
        if not target.dependents and not target.sticky:
            target.remove()  # Nothing uses it, so no holder stays.

    def would_remove(self) -> set["ItemNode"]:
        """The set of dependencies that `remove` would remove by propagation if invoked."""
        found: set[ItemNode] = set()
        to_visit: list[ItemNode] = [self]
        while to_visit:
            node = to_visit.pop()
            if node not in found:
                found.add(node)
                to_visit.extend(ref._holder for ref in node.dependents if ref.required)
        return found

    def remove(self):
        """Remove this node, then query all dependencies for removal also."""
        if not self.manager.is_stored(self.item):
            return  # Already removed, through another holder that required it.
        self.manager._unstore(self)  # From here on, releasing the references to it doesn't remove it again.
        dependents = list(self.dependents)
        for ref in dependents:
            ref._release_through_owner()
        for ref in list(self.references):
            ref._release_through_owner()
        self.manager._node_removed(self)

        for ref in dependents:
            if ref.required:
                ref._holder.remove()


class Reference[T]:
    """A reference through which a holder borrows another stored object (the target), keeping it alive until released.
    Obtained from `NewDataManager.reference`, whose caller owns it: they keep it, typically in a `ReferenceField` or
    `ReferenceList`, and release it when they no longer need it or when its `on_removed` is called."""
    __slots__ = ("_holder", "_target", "_required", "_on_removed")

    _required_by_default = True  # Whether the holder needs the target, unless the field holding the reference says otherwise.

    def __init__(self, holder: ItemNode, target: ItemNode, on_removed: OnRemoved):
        self._holder = holder
        self._target = target
        self._required: bool | None = None # None until a field sets it.
        self._on_removed = on_removed

    @property
    def required(self) -> bool:
        """Whether the holder is removed along with the target; otherwise it just loses this reference. Always false for
        owned targets, and for borrowed ones true unless the field holding the reference says otherwise."""
        if self._required is None:
            return self._required_by_default
        return self._required

    def get(self) -> T:
        return self._target.item

    def release(self):
        """Release the reference, which must not be used afterwards."""
        self._holder.manager._release(self)

    def _release_through_owner(self):
        """Have the owner release this reference, as its holder or target is removed, or release it directly if it has
        no owner."""
        if self._on_removed is None:
            self.release()
            return
        self._on_removed(self)
        assert self not in self._holder.references, "on_removed must release the reference."


class OwnedReference[T](Reference[T]):
    """A reference to a target that is part of its holder. Obtained from `NewDataManager.register_owned`."""
    __slots__ = ()

    _required_by_default = False


def _set_required(ref: Reference | None, required: bool | None):
    """Apply a field's `required` setting to a reference stored in it."""
    if ref is not None and required is not None:
        assert not (required and isinstance(ref, OwnedReference)), \
            "An owned reference can't be required: removing a part doesn't remove its owner."
        ref._required = required


class ReferenceField:
    """A helper class for storing a `Reference`, which releases the old reference when a new one is assigned."""

    def __init__(self, *, required: bool | None = None):
        """The `required` argument sets whether the holder requires the target (see `Reference.required`)."""
        self._required = required

    def __set_name__(self, owner: type, name: str):
        self._attribute = f"_{name}_reference"

    def __get__(self, instance: object | None, owner: type | None = None) -> Reference | None:
        if instance is None:
            return None  # Accessed on the class: the default, as used by dataclasses.
        return getattr(instance, self._attribute, None)

    def __set__(self, instance: object, value: Reference | None):
        old = getattr(instance, self._attribute, None)
        if old is not None and old is not value:
            old.release()  # Released first, so the attribute is unchanged if releasing fails.
        _set_required(value, self._required)
        setattr(instance, self._attribute, value)


class ReferenceList[T](MutableSequence[Reference[T]]):
    """A list of `Reference`s that releases every reference removed or replaced. Each reference is in it at most
    once, so its `remove` method can serve as their `on_removed`. `required` sets whether the holder requires their
    targets (see `Reference.required`)."""

    def __init__(self, references: Iterable[Reference[T]] = (), *, required: bool | None = None):
        self._required = required
        self._references: list[Reference[T]] = []
        self._replace(list(references))

    @property
    def targets(self) -> list[T]:
        return [ref.get() for ref in self._references]

    def release(self):
        """Release all the references, leaving the list empty."""
        self.clear()

    def _replace(self, references: list[Reference[T]]):
        """Make references the contents of the list, releasing the references it no longer contains. They are released
        first, so the list is unchanged if releasing fails."""
        assert len(set(references)) == len(references), "A reference can be in the list only once."
        for ref in self._references:
            if ref not in references:
                ref.release()
        for ref in references:
            _set_required(ref, self._required)
        self._references = references

    def __len__(self) -> int:
        return len(self._references)

    @overload
    def __getitem__(self, index: int) -> Reference[T]: ...
    @overload
    def __getitem__(self, index: slice) -> list[Reference[T]]: ...
    def __getitem__(self, index: Any) -> Any:
        return self._references[index]

    def __setitem__(self, index: Any, value: Any):
        references = list(self._references)
        references[index] = value
        self._replace(references)

    def __delitem__(self, index: int | slice):
        references = list(self._references)
        del references[index]
        self._replace(references)

    def clear(self):
        self._replace([])

    def insert(self, index: int, value: Reference[T]):
        assert value not in self._references, "A reference can be in the list only once."
        _set_required(value, self._required)
        self._references.insert(index, value)

    def __repr__(self) -> str:
        return f"ReferenceList({self._references!r})"
