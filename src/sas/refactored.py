import logging
from abc import ABCMeta, abstractmethod
from collections.abc import Callable

# This is ugly but necessary to avoid a cyclic dependency
from typing import TYPE_CHECKING, cast

from PySide6.QtWidgets import QDialog, QWidget

from sasdata.data import SasData
from sasdata.dataset_types import DatasetType

from sas.data_references import ReferenceList
from sas.stored_item import ItemCategory, StoredItem
from sas.tracked_objects import SasDataItem, TrackedPlot

if TYPE_CHECKING:
    from sas.data_manager import NewDataManager as DataManager

# What a perspective can accept, written in one of two ways:
#   - A DatasetType *instance*, e.g. one_dim: only SasDataItems whose data has exactly that dataset_type. Use this to
#     accept some kinds of SasData but not others.
#   - A StoredItem class, e.g. SasDataItem or TrendItem: any instance of that class.
DataFormat = DatasetType | type[StoredItem]

# Called with the datum once it has been sent to the perspective.
DataHandler = Callable[[StoredItem], None]


def matches_format(datum: StoredItem, data_format: DataFormat) -> bool:
    """Whether datum is of the given data format (see DataFormat)."""
    if isinstance(data_format, DatasetType):
        return isinstance(datum, SasDataItem) and datum.sas_data.dataset_type == data_format
    return isinstance(datum, data_format)


def _unique(data: list[StoredItem]) -> list[StoredItem]:
    """Drop repeats by identity. The same datum can be selected twice in the
    tree, e.g. at the top level and again under a trend."""
    unique: list[StoredItem] = []
    for datum in data:
        if not any(datum is seen for seen in unique):
            unique.append(datum)
    return unique

# TODO: None of these classes belong in here. This is a temporary location of
# them so I can sketch out what they should look like.

class _PerspectiveMeta(ABCMeta, type(QDialog)):
    """The metaclass of `Perspective`, which is both a Qt class and a `StoredItem`. ABCMeta comes first, as Qt's
    metaclass doesn't pass class creation on to it, which would leave subclasses sharing the isinstance cache of
    `StoredItem`."""


# NOTE: The main difference in this class is that it takes in SasData objects
# rather than QT Oobjects.
class Perspective(QDialog, StoredItem, metaclass=_PerspectiveMeta):
    def __init__(self, data_manager: "DataManager", parent : QWidget | None) -> None:
        super().__init__(parent)
        self._data_manager = data_manager
        self.perspective_number: int = -1 # Assigned by number_perspective.
        # The data sent to this perspective, and the plots it shows.
        self._data_references: ReferenceList[StoredItem] = ReferenceList()
        self._plot_references: ReferenceList[TrackedPlot] = ReferenceList()
        self.finished.connect(self.onDone)

    @property
    @abstractmethod
    def name(self) -> str:
        """Name of the perspective"""

    @property
    @abstractmethod
    def title(self) -> str:
        """Window title"""

    @property
    @abstractmethod
    def accepted_data(self) -> list[tuple[DataFormat, DataHandler]]:
        """Master list of the data formats this perspective accepts, each paired
        with the handler that is called when data of that format is sent to it.
        The first matching entry wins."""

    def handler_for(self, datum: StoredItem) -> DataHandler | None:
        for data_format, handler in self.accepted_data:
            if matches_format(datum, data_format):
                return handler
        return None

    def accepts(self, datum: StoredItem) -> bool:
        return self.handler_for(datum) is not None

    def rejection_reason(self, datum: StoredItem) -> str | None:
        """Why this datum can't be used even though its format is accepted, or
        None if it can. Unlike accepts(), this is only checked when data is
        actually sent, so Send stays enabled and the user is told the reason."""
        return None

    @property
    @abstractmethod
    def supports_multiple_data(self) -> bool:
        """Whether multiple data can be sent to the perspective. If not, data
        needs to be removed before it can be sent."""

    @property
    def display_name(self) -> str:
        return f"{self.title} #{self.perspective_number}"

    @property
    def category(self) -> ItemCategory:
        return ItemCategory.PERSPECTIVE

    @abstractmethod
    def setData(self, data_item: list[SasData], is_batch: bool=False):
        pass

    # TODO: For this to work, there needs to be some way of identifying the
    # data. This could be done by the name but this may not be ideal.
    # Alternatively, SasData objects could be made hashable, and since SasData
    # objects should be immutable, this should suffice.
    @abstractmethod
    def removeData(self, data: SasData | list[SasData]):
        raise NotImplementedError(f"Remove data not implemented in {self.name}")

    @property
    def allowBatch(self) -> bool:
        return False

    @property
    def allowSwap(self) -> bool:
        return False

    def onDone(self):
        if self._data_manager.is_tracked(self):
            self._data_manager.remove_data(self)
        logging.info(f'Perspective {self.title} done.')

    def _rejectionReason(self, data: list[StoredItem]) -> str | None:
        existing = self.associatedData
        if not self.supports_multiple_data and len(existing) + len(data) > 1:
            return f"{self.title} doesn't support multiple data being sent to it."
        for datum in data:
            if not self._data_manager.is_tracked(datum):
                return "This data is no longer loaded."
            if not self.accepts(datum):
                return f"{self.title} does not support this data."
            if any(existing_datum is datum for existing_datum in existing):
                return f"This data has already been sent to {self.display_name}."
        return None

    def canAccept(self, data: StoredItem | list[StoredItem]) -> bool:
        """Whether all of the given data can be sent to this perspective in one go."""
        if not isinstance(data, list):
            data = [data]
        data = _unique(data)
        return len(data) > 0 and self._rejectionReason(data) is None

    def checkCanAccept(self, data: StoredItem | list[StoredItem]):
        """Raise a ValueError if the given data can't all be sent to this
        perspective in one go."""
        if not isinstance(data, list):
            data = [data]
        reason = self._rejectionReason(_unique(data))
        if reason is not None:
            raise ValueError(reason)
        # Checked only here, not in canAccept, so Send stays enabled and the user gets told why.
        for datum in data:
            reason = self.rejection_reason(datum)
            if reason is not None:
                raise ValueError(reason)

    def acceptData(self, data: StoredItem | list[StoredItem]):
        """Send all of the given data to this perspective, or none of it. Raises
        a ValueError if it can't all be accepted (see `checkCanAccept`), before
        anything is sent. Each datum is then passed to its handler (see
        `accepted_data`)."""
        if not isinstance(data, list):
            data = [data]
        data = _unique(data)
        self.checkCanAccept(data)
        for datum in data:
            self._data_references.append(self._data_manager.reference(self, datum, self._data_references.remove))
        for datum in data:
            handler = self.handler_for(datum)
            assert handler is not None, "checkCanAccept only lets accepted data through"
            handler(datum)
        # What this perspective accepts has changed, now that the references are stored.
        self._data_manager.notify_changed(self)

    def addPlot(self, plot: TrackedPlot):
        """Show a new plot as one of this perspective's plots. The plot belongs
        to the perspective, so it is removed (and its window closed) along with
        the perspective, or by `clearPlots`. It must not be tracked yet; fill in
        its references after adding it."""
        self._plot_references.append(self._data_manager.register_owned(self, plot, self._plot_references.remove))

    def clearPlots(self):
        """Stop showing this perspective's plots, e.g. before replacing them
        with new results."""
        self._plot_references.clear()

    @property
    def associatedData(self) -> list[StoredItem]:
        """The data sent to this perspective."""
        return self._data_references.targets

    def _singleAssociatedItemOfType(self, expected_type: type[StoredItem]) -> StoredItem | None:
        if [data_format for data_format, _ in self.accepted_data] != [expected_type] or self.supports_multiple_data:
            raise ValueError(f"This property can only be used if the perspective only accepts one {expected_type.__name__} object.")
        if len(self.associatedData) == 0:
            return None
        return self.associatedData[0]

    @property
    def associatedDataItem(self) -> SasDataItem | None:
        return cast(SasDataItem | None, self._singleAssociatedItemOfType(SasDataItem))

    @property
    def associatedPlots(self) -> list[TrackedPlot]:
        return self._plot_references.targets

class Theory:
    # TODO: Need to put stuff here that is unique to Theory. Right now, looking
    # at the current SasView codebase, it seems they are all just Data1Ds with
    # nothing else special.
    pass


def number_perspective(to_number: Perspective, existing: list[Perspective]):
    """Give to_number the lowest number not used by an existing perspective of
    the same kind. Must be called before the perspective is added to the data
    manager, as its name depends on the number."""
    number = 1
    # TODO: Comparing titles might not be the best way to do this.
    relevant_perspective_numbers = [p.perspective_number for p in existing if p.title == to_number.title]
    while number in relevant_perspective_numbers:
        number += 1
    to_number.perspective_number = number
