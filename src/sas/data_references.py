"""The holder's side of the data manager: handles to tracked objects, and the
attributes that hold them.

A holder uses a tracked object (the target) through a `DataReference`, obtained
from `NewDataManager.reference`. The data manager keeps its own record of every
reference, so dropping the handle does nothing: it is only released when
`release()` is called on it, or when its holder is destroyed. To make that hard
to get wrong, keep handles in a `ReferenceField` or a `ReferenceList`, which
release a handle as soon as it is replaced or removed.

A reference also records how the holder relates to its target, which decides
what happens to the holder when the target is removed from the explorer:

- Owned or borrowed. A target registered with `NewDataManager.register_owned`
  is part of its holder, such as a perspective's result plots, and is held
  through an `OwnedReference`. One referenced with `NewDataManager.reference`
  is borrowed from elsewhere, such as the data in a trend, and is held through
  a plain `DataReference`.
- Required or optional (`DataReference.required`). A holder that loses a
  required target is removed along with it. One that loses only optional
  targets stays, and just loses those references. By default, borrowed targets
  are required and owned ones optional. The field holding the reference can
  override this (see `ReferenceField` and `ReferenceList`), and so can the
  holder, by defining `survives_losing` (see `RemovalAware`).

This module must not depend on Qt, nor import `sas.data_manager` at runtime
(`sas.data_manager` imports `sas.tracked_objects`, which imports this module).
"""
from collections.abc import Iterable, MutableSequence
from typing import TYPE_CHECKING, Any, Protocol, overload, runtime_checkable

if TYPE_CHECKING:
    from sas.data_manager import NewDataManager, _Node


class DataReference[T]:
    """A handle through which a holder uses a tracked object (the target),
    keeping it alive. Obtained from `NewDataManager.reference`, which borrows
    the target. Release it once the holder no longer needs the target; all of a
    holder's references are released automatically when the holder itself is
    destroyed."""
    __slots__ = ("_manager", "_holder", "_target", "_released", "_required")

    # Whether the holder needs the target, unless the field holding the reference says otherwise.
    _required_by_default = True

    def __init__(self, manager: "NewDataManager", holder: "_Node", target: "_Node"):
        self._manager = manager
        self._holder = holder
        self._target = target
        self._released = False
        # None until a field sets it.
        self._required: bool | None = None

    @property
    def required(self) -> bool:
        """Whether the holder is removed along with the target, rather than just
        losing this reference (unless the holder decides otherwise, see
        `RemovalAware`). Set by the field holding the reference; if it doesn't,
        borrowed targets are required and owned ones optional."""
        if self._required is None:
            return self._required_by_default
        return self._required

    def get(self) -> T:
        if self._released:
            raise ValueError("This reference has been released.")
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
    """A reference to a target that is part of its holder, rather than borrowed
    from elsewhere. Obtained from `NewDataManager.register_owned`, which
    registers the target. Unless the field holding it says otherwise, the
    holder can do without the target."""
    __slots__ = ()

    _required_by_default = False


@runtime_checkable
class RemovalAware(Protocol):
    """A holder deciding for itself whether it can do without targets that are
    being removed. Holders that don't define `survives_losing` are removed if
    any of the targets they lose is required (see `DataReference.required`)."""

    def survives_losing(self, lost: list[DataReference]) -> bool:
        """Whether this holder stays when the targets of the lost references
        are removed. Only those references are released, and the holder is then
        sent `data_changed`. Returning False removes the holder too.

        This is only a question: it may be asked several times, with more
        references each time, while working out what a removal takes with it,
        and also for removals that are only previewed. It must not change
        anything, and losing more must never turn False back into True."""
        ...


def _set_required(ref: DataReference | None, required: bool | None):
    """Apply a field's `required` setting to a reference stored in it."""
    if ref is not None and required is not None:
        ref._required = required


class ReferenceField:
    """An attribute holding a `DataReference`, or None. Assigning to it releases
    the reference it replaces, so a holder can't keep its old target alive by
    accident:

        class Plot:
            data = ReferenceField()

        plot.data = manager.reference(plot, d1)
        plot.data = manager.reference(plot, d2)  # releases the reference to d1
        plot.data = None                         # releases the reference to d2

    It can also be used as the default of a dataclass field, which then defaults
    to None:

        data: DataReference[SasData] | None = ReferenceField()

    required overrides whether the holder can do without the targets of the
    references stored in it (see `DataReference.required`):

        modifier: DataReference[PlotModifier] | None = ReferenceField(required=False)
    """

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
            # Accessed on the class: the default, as used by dataclasses.
            return None
        return getattr(instance, self._attribute, None)

    def __set__(self, instance: object, value: DataReference | None):
        old = getattr(instance, self._attribute, None)
        # Released first, so the attribute is unchanged if releasing fails.
        if old is not None and old is not value:
            old.release()
        _set_required(value, self._required)
        setattr(instance, self._attribute, value)


class ReferenceList[T](MutableSequence[DataReference[T]]):
    """A list of `DataReference`s that releases every reference removed from it,
    whether by `remove`, `pop`, `del`, `clear` or by being replaced.

    required overrides whether the holder can do without the targets of the
    references stored in it (see `DataReference.required`). As the default of a
    dataclass field:

        modifiers: ReferenceList[PlotModifier] = field(
            default_factory=partial(ReferenceList, required=False))
    """

    def __init__(self, references: Iterable[DataReference[T]] = (), *, required: bool | None = None):
        self._required = required
        self._references: list[DataReference[T]] = []
        self._replace(list(references))

    @property
    def targets(self) -> list[T]:
        """The targets of the references that haven't been released."""
        return [ref.get() for ref in self._references if ref]

    def release(self):
        """Release all the references, leaving the list empty."""
        self.clear()

    def _replace(self, references: list[DataReference[T]]):
        """Make references the contents of the list, releasing the references
        it no longer contains. They are released first, so the list is
        unchanged if releasing fails."""
        for ref in self._references:
            # The same reference may also be in the list at another index.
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
        _set_required(value, self._required)
        self._references.insert(index, value)

    def __repr__(self) -> str:
        return f"ReferenceList({self._references!r})"
