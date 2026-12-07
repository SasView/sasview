"""References between objects in the data manager, and the attributes that hold them."""
from collections.abc import Iterable, MutableSequence
from typing import TYPE_CHECKING, Any, overload

if TYPE_CHECKING:
    from sas.data_manager import NewDataManager, _Node


class DataReference[T]:
    """A reference through which a holder borrows another stored object (the target), keeping it alive until released. 
    Obtained from `NewDataManager.reference`, and best kept in a `ReferenceField` or `ReferenceList`, which release it 
    when it is replaced or removed."""
    __slots__ = ("_manager", "_holder", "_target", "_released", "_required")

    _required_by_default = True  # Whether the holder needs the target, unless the field holding the reference says otherwise.

    def __init__(self, manager: "NewDataManager", holder: "_Node", target: "_Node"):
        self._manager = manager
        self._holder = holder
        self._target = target
        self._released = False
        self._required: bool | None = None # None until a field sets it.

    @property
    def required(self) -> bool:
        """Whether the holder is removed along with the target; otherwise it just loses this reference. Set by the field
        holding the reference, and by default true for borrowed targets and false for owned ones."""
        if self._required is None:
            return self._required_by_default
        return self._required

    def get(self) -> T:
        assert not self._released, "This reference has been released."
        return self._target.data

    @property
    def released(self) -> bool:
        return self._released

    def __bool__(self) -> bool:
        """False once released, so `if ref:` checks whether it can be used."""
        return not self._released

    def release(self):
        if not self._released:
            self._manager._release(self)


class OwnedReference[T](DataReference[T]):
    """A reference to a target that is part of its holder. Obtained from `NewDataManager.register_owned`."""
    __slots__ = ()

    _required_by_default = False


def _set_required(ref: DataReference | None, required: bool | None):
    """Apply a field's `required` setting to a reference stored in it."""
    if ref is not None and required is not None:
        ref._required = required


class ReferenceField:
    """An attribute holding a `DataReference` or None, which releases the reference it replaces when assigned to.
    `required` sets whether the holder requires its target (see `DataReference.required`)."""

    def __init__(self, *, required: bool | None = None):
        self._required = required

    def __set_name__(self, owner: type, name: str):
        self._attribute = f"_{name}_reference"

    @overload
    def __get__(self, instance: None, owner: type | None = None) -> None: ...
    @overload
    def __get__(self, instance: object, owner: type | None = None) -> DataReference | None: ...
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
    """A list of `DataReference`s that releases every reference removed or replaced, and drops references released
    elsewhere, e.g. when their target is removed. `required` sets whether the holder requires their targets (see
    `DataReference.required`)."""

    def __init__(self, references: Iterable[DataReference[T]] = (), *, required: bool | None = None):
        self._required = required
        self._references: list[DataReference[T]] = []
        self._replace(list(references))

    @property
    def _live(self) -> list[DataReference[T]]:
        """The references, after dropping those that have been released."""
        self._references = [ref for ref in self._references if ref]
        return self._references

    @property
    def targets(self) -> list[T]:
        return [ref.get() for ref in self._live]

    def release(self):
        """Release all the references, leaving the list empty."""
        self.clear()

    def _replace(self, references: list[DataReference[T]]):
        """Make references the contents of the list, releasing the references it no longer contains. They are released
        first, so the list is unchanged if releasing fails."""
        for ref in self._live:
            if not any(ref is kept for kept in references):  # The same reference may also be in the list at another index.
                ref.release()
        for ref in references:
            _set_required(ref, self._required)
        self._references = references

    def __len__(self) -> int:
        return len(self._live)

    @overload
    def __getitem__(self, index: int) -> DataReference[T]: ...
    @overload
    def __getitem__(self, index: slice) -> list[DataReference[T]]: ...
    def __getitem__(self, index: Any) -> Any:
        return self._live[index]

    def __setitem__(self, index: Any, value: Any):
        references = list(self._live)
        references[index] = value
        self._replace(references)

    def __delitem__(self, index: int | slice):
        references = list(self._live)
        del references[index]
        self._replace(references)

    def clear(self):
        self._replace([])

    def insert(self, index: int, value: DataReference[T]):
        _set_required(value, self._required)
        self._live.insert(index, value)

    def __repr__(self) -> str:
        return f"ReferenceList({self._references!r})"
