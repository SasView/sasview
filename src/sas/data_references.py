"""The graph of objects in the data manager: a node for each stored object, the references between them, and the
attributes that hold references."""
from collections.abc import Callable, Iterable, MutableSequence
from typing import TYPE_CHECKING, Any, overload

from sas.stored_item import StoredItem

if TYPE_CHECKING:
    from sas.data_manager import NewDataManager

# Called with a reference that must go, because its holder or target is removed; it must release the reference, e.g. by
# clearing the field holding it. None when there is nothing to clean up, so the reference is released directly.
type OnRemoved = Callable[[DataReference], None] | None


class DataNode:
    """A stored object, with the references it holds and the references to it (its dependents). Removing it also removes
    the holders that require it, and has the owners of all remaining references from and to it release them."""
    __slots__ = ("manager", "data", "top_level", "references", "dependents", "_removed")

    def __init__(self, manager: "NewDataManager", data: StoredItem):
        self.manager = manager
        self.data = data
        self.top_level = False  # Whether the object is shown at the top level, which keeps it stored even when unused.
        self.references: list[DataReference] = []  # The references this node holds, in the order they were made.
        self.dependents: list[DataReference] = []  # The references to this node.
        self._removed = False  # Set once removal starts, so releasing its last dependent doesn't remove it again.

    def link[R: DataReference](self, target: "DataNode", kind: type[R], on_removed: OnRemoved) -> R:
        """A new reference of type kind from this node to target. target must not already depend on this node, as a
        cycle would keep its members alive forever."""
        assert not target.reaches(self), f"{target.data!r} already depends on {self.data!r}."
        ref = kind(self, target, on_removed)
        self.references.append(ref)
        target.dependents.append(ref)
        return ref

    def reaches(self, goal: "DataNode") -> bool:
        """Whether goal can be reached from this node by following references."""
        to_visit: list[DataNode] = [self]
        visited: set[int] = set()
        while to_visit:
            node = to_visit.pop()
            if node is goal:
                return True
            if id(node) not in visited:
                visited.add(id(node))
                to_visit.extend(ref._target for ref in node.references)
        return False

    def release(self, ref: "DataReference"):
        """Drop ref, one of this node's references, and remove its target if nothing else uses it."""
        self.manager._assert_owning_thread()
        assert any(held is ref for held in self.references), "This reference has already been released."
        self.references.remove(ref)
        ref._target.dependents.remove(ref)
        self.manager._reference_released(ref)
        ref._target.remove_if_unused()

    def remove_if_unused(self):
        if not self.dependents and not self.top_level and not self._removed:
            self._remove_alone()

    def removal(self) -> list["DataNode"]:
        """What removing this node takes with it (see `removal_of`). Nothing is changed."""
        return DataNode.removal_of([self])

    def remove(self):
        """Remove this node, along with everything `removal` lists."""
        DataNode.remove_all([self])

    @staticmethod
    def removal_of(nodes: list["DataNode"]) -> list["DataNode"]:
        """What removing nodes takes with it: the nodes themselves and every holder that requires something removed (see
        `DataReference.required`), users before the objects they use. Removal moves from objects to their users only, so
        the owner of a removed part loses it but stays. Nothing is changed."""
        removed: dict[int, DataNode] = {}
        to_remove = list(nodes)
        while to_remove:
            node = to_remove.pop(0)
            if id(node) not in removed:
                removed[id(node)] = node
                to_remove.extend(ref._holder for ref in node.dependents if ref.required)

        ordered: list[DataNode] = []
        visited: set[int] = set()

        def visit(node: DataNode):
            if id(node) in visited:
                return
            visited.add(id(node))
            # References can't form cycles, so this ends, and puts every removed holder of a node before the node itself.
            for ref in node.dependents:
                if id(ref._holder) in removed:
                    visit(ref._holder)
            ordered.append(node)

        for node in removed.values():
            visit(node)
        return ordered

    @staticmethod
    def remove_all(nodes: list["DataNode"]):
        """Remove nodes along with everything `removal_of` lists, and the targets nothing else uses afterwards. Holders
        that stay lose their references to removed nodes, and are reported to the manager once everything is removed."""
        removed = DataNode.removal_of(nodes)
        removed_ids = {id(node) for node in removed}
        survivors: list[DataNode] = []
        for node in removed:
            for ref in node.dependents:
                holder = ref._holder
                if id(holder) not in removed_ids and not any(holder is survivor for survivor in survivors):
                    survivors.append(holder)

        # Users come first, so every holder that requires a node is removed before it.
        for node in removed:
            if not node._removed:  # Otherwise already removed, as something removed before it was its last user.
                node._remove_alone()
        if removed:
            removed[0].manager._holders_changed(survivors)

    def _remove_alone(self):
        """Remove the node, having the owners of the references to it and of its own references release them. Holders
        that require the node must be removed before it."""
        self._removed = True
        for ref in list(self.dependents):
            assert not ref.required, "Holders that require a removed object are removed before it."
            self._inform(ref)
        for ref in list(self.references):
            self._inform(ref)
        self.manager._node_removed(self)

    @staticmethod
    def _inform(ref: "DataReference"):
        """Have the owner of ref release it, or release it directly if it has none."""
        if ref._on_removed is None:
            ref.release()
            return
        ref._on_removed(ref)
        assert not any(held is ref for held in ref._holder.references), "on_removed must release the reference."


class DataReference[T]:
    """A reference through which a holder borrows another stored object (the target), keeping it alive until released.
    Obtained from `NewDataManager.reference`, whose caller owns it: they keep it, typically in a `ReferenceField` or
    `ReferenceList`, and release it when they no longer need it or when its `on_removed` is called."""
    __slots__ = ("_holder", "_target", "_required", "_on_removed")

    _required_by_default = True  # Whether the holder needs the target, unless the field holding the reference says otherwise.

    def __init__(self, holder: DataNode, target: DataNode, on_removed: OnRemoved):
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
        return self._target.data

    def release(self):
        """Release the reference, which must not be used afterwards."""
        self._holder.release(self)


class OwnedReference[T](DataReference[T]):
    """A reference to a target that is part of its holder. Obtained from `NewDataManager.register_owned`."""
    __slots__ = ()

    _required_by_default = False


def _set_required(ref: DataReference | None, required: bool | None):
    """Apply a field's `required` setting to a reference stored in it."""
    if ref is not None and required is not None:
        assert not (required and isinstance(ref, OwnedReference)), \
            "An owned reference can't be required: removing a part doesn't remove its owner."
        ref._required = required


class ReferenceField:
    """A helper class for storing a `DataReference`, which releases the old reference when a new one is assigned."""

    def __init__(self, *, required: bool | None = None):
        """The `required` argument sets whether the holder requires the target (see `DataReference.required`)."""
        self._required = required

    def __set_name__(self, owner: type, name: str):
        self._attribute = f"_{name}_reference"

    def __get__(self, instance: object | None, owner: type | None = None) -> DataReference | None:
        if instance is None:
            return None  # Accessed on the class: the default, as used by dataclasses.
        return getattr(instance, self._attribute, None)

    def __set__(self, instance: object, value: DataReference | None):
        old = getattr(instance, self._attribute, None)
        if old is not None and old is not value:
            old.release()  # Released first, so the attribute is unchanged if releasing fails.
        _set_required(value, self._required)
        setattr(instance, self._attribute, value)


class ReferenceList[T](MutableSequence[DataReference[T]]):
    """A list of `DataReference`s that releases every reference removed or replaced. Each reference is in it at most
    once, so its `remove` method can serve as their `on_removed`. `required` sets whether the holder requires their
    targets (see `DataReference.required`)."""

    def __init__(self, references: Iterable[DataReference[T]] = (), *, required: bool | None = None):
        self._required = required
        self._references: list[DataReference[T]] = []
        self._replace(list(references))

    @property
    def targets(self) -> list[T]:
        return [ref.get() for ref in self._references]

    def release(self):
        """Release all the references, leaving the list empty."""
        self.clear()

    def _replace(self, references: list[DataReference[T]]):
        """Make references the contents of the list, releasing the references it no longer contains. They are released
        first, so the list is unchanged if releasing fails."""
        assert len({id(ref) for ref in references}) == len(references), "A reference can be in the list only once."
        for ref in self._references:
            if not any(ref is kept for kept in references):
                ref.release()
        for ref in references:
            _set_required(ref, self._required)
        self._references = references

    def __len__(self) -> int:
        return len(self._references)

    @overload
    def __getitem__(self, index: int) -> DataReference[T]: ...
    @overload
    def __getitem__(self, index: slice) -> list[DataReference[T]]: ...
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

    def insert(self, index: int, value: DataReference[T]):
        assert not any(ref is value for ref in self._references), "A reference can be in the list only once."
        _set_required(value, self._required)
        self._references.insert(index, value)

    def __repr__(self) -> str:
        return f"ReferenceList({self._references!r})"
