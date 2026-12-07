"""Objects stored in the data manager, such as loaded data, fits and plots."""
from abc import ABC
from dataclasses import dataclass, field
from functools import partial

from sasdata.data import SasData
from sasdata.trend import NamedTrend

from sas.data_references import DataReference, OwnedReference, ReferenceField, ReferenceList
from sas.refactored_plotting.PlotModifiers import PlotModifier
from sas.stored_item import ItemCategory, StoredItem


class FitModelParameters(ABC):
    pass


@dataclass(eq=False)  # Identity based equality and hashing: two items holding equal data are still different objects.
class SasDataItem(StoredItem):
    """Stores a `SasData`, such as a loaded measurement or a fitted curve."""
    sas_data: SasData

    @property
    def display_name(self) -> str:
        return self.sas_data.name

    @property
    def category(self) -> ItemCategory:
        return ItemCategory.DATA


@dataclass(eq=False)
class TrendItem(StoredItem):
    """Stores a trend, borrowing the items that hold its data. Stored with `NewDataManager.register_trend`."""
    trend: NamedTrend
    data: ReferenceList[SasDataItem] = field(default_factory=ReferenceList)

    @property
    def display_name(self) -> str:
        return self.trend.name

    @property
    def category(self) -> ItemCategory:
        return ItemCategory.TREND


@dataclass(eq=False)
class TrackedFit(StoredItem):
    """The result of fitting a model to data (or a theory, without data). Fill in its curve with `register_owned` once
    the fit is stored."""
    model_parameters: FitModelParameters
    curve: OwnedReference[SasDataItem] | None = ReferenceField()
    data: DataReference[SasDataItem] | None = ReferenceField()

    @property
    def display_name(self) -> str:
        if self.data:
            return f"Fit of {self.data.get().display_name}"
        else:
            # TODO: Could potentially return a more elaborate name of what the theory object is about.
            return "Theory"

    @property
    def category(self) -> ItemCategory:
        return ItemCategory.DATA  # TODO: Theories aren't told apart yet; classify them once they are.


@dataclass(eq=False)
class TrackedPlot(StoredItem):
    """Description of a plot: what is plotted and how."""
    data: DataReference[SasDataItem] | None = ReferenceField()
    fit: DataReference[TrackedFit] | None = ReferenceField()
    modifiers: ReferenceList[PlotModifier] = field(default_factory=partial(ReferenceList, required=False))

    @property
    def display_name(self) -> str:
        if self.data:
            return f"Plot of {self.data.get().display_name}"
        else:
            return "Empty Plot"

    @property
    def category(self) -> ItemCategory:
        return ItemCategory.PLOT
