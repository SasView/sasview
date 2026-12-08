"""The graph of objects in the data manager: a node for each stored object, the references between them, and the
attributes that hold references."""
from collections.abc import Callable, Iterable, MutableSequence
from functools import partial
from typing import TYPE_CHECKING, Any, overload

from sas.stored_item import StoredItem

if TYPE_CHECKING:
    from sas.data_manager import NewDataManager

class ItemNode:
    """A stored object, with the references it holds and the references to it (its dependents). Removing it also removes
    its parts and the holders that require it, and releases all remaining references from and to it."""
    __slots__ = ("manager", "item", "references", "dependents")

    def __init__(self, manager: "NewDataManager", item: StoredItem):
        self.manager = manager
        self.item = item
        self.references: list[Reference] = []  # The references this node depends on.
        self.dependents: list[Reference] = []  # The references to this node.

    def hold[R: Reference](self, target: "ItemNode", kind: type[R]) -> R:
        """Hold a new reference of type kind to target."""
        assert not target.reaches(self), f"{target.item!r} already depends on {self.item!r} (cycle)."
        ref = kind(self, target)
        self.references.append(ref)
        target.dependents.append(ref)
        return ref

    def reaches(self, target: "ItemNode") -> bool:
        """Whether target can be reached from this node by following references."""
        to_visit: list[ItemNode] = [self]
        visited: set[ItemNode] = set()
        while to_visit:
            node = to_visit.pop()
            if node is target:
                return True
            if node not in visited:
                visited.add(node)
                to_visit.extend(ref._upstream for ref in node.references)
        return False

    @property
    def owner(self) -> "ItemNode":
        """The node holding the `OwnedReference` to this node: the data manager's root for a top-level item."""
        return next(ref._downstream for ref in self.dependents if isinstance(ref, OwnedReference))

    def release(self, ref: "Reference"):
        """Drop ref, one of this node's references. Releasing an `OwnedReference` removes its target, even if others use
        it: every stored object is owned by exactly one node, and lives exactly as long as its owner's reference."""
        assert ref in self.references, "This reference has already been released (or was never referenced by this node)."
        self.references.remove(ref)
        target = ref._upstream
        target.dependents.remove(ref)
        self.manager._reference_released(ref)
        if isinstance(ref, OwnedReference):
            target.remove()

    def would_remove(self) -> set["ItemNode"]:
        """The nodes `remove` would remove: this node, the nodes that require a removed node, and the parts of removed
        nodes."""
        found: set[ItemNode] = set()
        to_visit: list[ItemNode] = [self]
        while to_visit:
            node = to_visit.pop()
            if node not in found:
                found.add(node)
                to_visit.extend(ref._downstream for ref in node.dependents if ref.required)
                to_visit.extend(ref._upstream for ref in node.references if isinstance(ref, OwnedReference))
        return found

    def remove(self):
        """Remove this node, then query all dependencies for removal also."""
        if not self.manager.is_stored(self.item):
            return  # Already removed, through another holder that required it.
        self.manager._unstore(self)  # From here on, releasing the references to it doesn't remove it again.
        dependents = list(self.dependents)
        for ref in dependents + list(self.references):
            ref.release()
        self.manager._node_removed(self)

        for ref in dependents:
            if ref.required:
                ref._downstream.remove()


class Reference[T]:
    """
    A downstream item's use of an upstream item. The downstream item holds the reference; the upstream item stays
    stored while any reference to it exists.
    Removing the downstream item releases the reference.
    Removing the upstream item removes the downstream item if the reference is required, and otherwise only releases
    the reference.
    """

    # we use a different terminology inside the Reference classes for clarity
    __slots__ = ("_downstream", "_upstream", "_required", "_on_released")

    def __init__(self, downstream: ItemNode, upstream: ItemNode):
        self._downstream = downstream
        self._upstream = upstream
        self._required = True
        self._on_released: Callable[[], None] | None = None  # Used for internal clean-up when the reference is released.

    @property
    def required(self) -> bool:
        """Whether removing the upstream item also removes the downstream item."""
        return self._required

    def _set_required(self, required: bool):
        """Set `required`, as the field storing the reference says."""
        self._required = required

    def get(self) -> T:
        return self._upstream.item

    def release(self):
        """Release the reference."""
        self._downstream.manager._release(self)


class _UnrequiredReference[T](Reference[T]):
    """A reference whose downstream item never requires its upstream item."""
    __slots__ = ()

    @property
    def required(self) -> bool:
        return False

    def _set_required(self, required: bool):
        assert not required, f"A {type(self).__name__} can't be required."


class OwnedReference[T](_UnrequiredReference[T]):
    """A reference to an upstream item that is part of the downstream item.
    Removing the downstream item also removes the upstream item.
    Removing the upstream item does not remove the downstream item.
    """
    __slots__ = ()


class IndependentReference[T](_UnrequiredReference[T]):
    """A reference to an upstream item the downstream item made and handed over to the data manager.
    Removing the downstream item does not remove the upstream item.
    Removing the upstream item does not remove the downstream item.
    """
    __slots__ = ()


def _store(ref: Reference, required: bool | None, on_released: Callable[[], None]):
    """Prepare ref for being stored in a field: apply the field's `required` setting, and record on_released, the
    field's handler for ref being released."""
    assert ref._on_released is None, "A reference can be in only one field."
    if required is not None:
        ref._set_required(required)
    ref._on_released = on_released


class ReferenceField:
    """A helper class for storing a `Reference`, which releases the old reference when a new one is assigned, and
    becomes None when the reference is released elsewhere, e.g. because its target is removed."""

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
        if old is value:
            return
        if old is not None:
            old.release()  # Its handler, _released, clears the attribute.
        if value is not None:
            _store(value, self._required, partial(self._released, instance, value))
        setattr(instance, self._attribute, value)

    def _released(self, instance: object, ref: Reference):
        """Handle ref being released: clear the attribute of instance if it still holds ref."""
        if getattr(instance, self._attribute, None) is ref:
            setattr(instance, self._attribute, None)


class ReferenceList[T](MutableSequence[Reference[T]]):
    """A list of `Reference`s that releases every reference removed or replaced, and stops holding every reference
    released elsewhere, e.g. because its target is removed. Each reference is in it at most once. `required` sets
    whether the holder requires their targets (see `Reference.required`)."""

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
        for ref in list(self._references):
            if ref not in references:
                ref.release()  # Its handler, _released, takes it out of self._references.
        for ref in references:
            if ref not in self._references:
                _store(ref, self._required, partial(self._released, ref))
        self._references = references

    def _released(self, ref: Reference[T]):
        """Handle ref being released: take it out of the list if it is still there."""
        if ref in self._references:
            self._references.remove(ref)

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
        _store(value, self._required, partial(self._released, value))
        self._references.insert(index, value)

    def __repr__(self) -> str:
        return f"ReferenceList({self._references!r})"
